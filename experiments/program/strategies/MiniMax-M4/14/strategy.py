# -*- coding: utf-8 -*-
"""Online recall policy for the silent-listener task.

Only the Python standard library is used.  The policy learns from the
hand-over history, then updates its outcome and future-value models from the
weekly event stream.  It intentionally returns a small, strictly typed Action
object and never emits an id twice in one week.
"""

import math
import random
import time

N = 10000
WEEKS = list(range(-15, 1))

# --------------------------------------------------------------------------
# Feature indexing.  Features are sparse binary indicators; the action tuple
# is (message, release, trial, discount, offer, unknown_offer).
# --------------------------------------------------------------------------
_FMAP = {}
_FKEYS = []


def _fi(key):
    i = _FMAP.get(key)
    if i is None:
        i = len(_FKEYS)
        _FMAP[key] = i
        _FKEYS.append(key)
    return i


_BIAS = _fi(("bias", 0))
_A_MSG = _fi(("a", "msg"))
_A_OFFER = _fi(("a", "offer"))
_A_UNKNOWN = _fi(("a", "unknown"))
_A_REL = _fi(("a", "release"))
_A_REL_UNKNOWN = _fi(("a", "release_unknown"))
_A_TRIAL = _fi(("a", "trial"))
_A_DISC = _fi(("a", "disc"))
_A_D1 = _fi(("a", "d1"))
_A_D2 = _fi(("a", "d2"))
_A_D3 = _fi(("a", "d3"))
_A_D4 = _fi(("a", "d4"))
_A_D5 = _fi(("a", "d5"))
_A_MSG_OFFER = _fi(("a", "msg_offer"))

# Context positions.
C_WORK, C_ACTIVE, C_EXPIRED, C_REL, C_SINCE, C_GAP, C_UPD, C_RIVAL = range(8)
C_L4, C_L8, C_O8, C_M8, C_RESP, C_PROG, C_AUTH, C_CONTACT = range(8, 16)
C_LASTMSG, C_LASTORD, C_EVERO, C_WEEK = range(16, 20)

_MSG_INTER = (C_ACTIVE, C_EXPIRED, C_REL, C_SINCE, C_GAP, C_UPD,
              C_RIVAL, C_L8, C_O8, C_M8, C_RESP, C_WORK, C_WEEK,
              C_LASTMSG)
_OFFER_INTER = (C_EXPIRED, C_REL, C_SINCE, C_GAP, C_UPD, C_L8, C_O8,
                C_M8, C_WORK, C_RESP)
_REL_INTER = (C_UPD, C_GAP, C_RIVAL, C_WORK, C_SINCE, C_ACTIVE,
              C_EXPIRED, C_L8, C_RESP)
_TRIAL_INTER = (C_EXPIRED, C_REL, C_SINCE, C_GAP, C_UPD, C_L8, C_O8,
                C_M8, C_RESP, C_WORK, C_LASTORD)
_DISC_INTER = (C_EXPIRED, C_REL, C_SINCE, C_GAP, C_UPD, C_L8, C_O8,
               C_M8, C_RESP, C_WORK, C_LASTORD)

_BASE_CACHE = {}
_ACTION_CACHE = {}


def _add(x, key):
    # Pre-registered action/bias constants are already feature indices.  Only
    # tuple keys are looked up/registered in the sparse feature map.
    if type(key) is int:
        x.append(key)
    else:
        x.append(_fi(key))


def _bin_since(s):
    if s < 0:
        return 0
    if s <= 2:
        return 0
    if s == 3:
        return 1
    if s == 4:
        return 2
    if s == 5:
        return 3
    if s == 6:
        return 4
    if s <= 8:
        return 5
    if s <= 10:
        return 6
    if s <= 13:
        return 7
    return 8


def _bin_gap(g):
    if g <= 0:
        return 0
    if g == 1:
        return 1
    if g == 2:
        return 2
    if g == 3:
        return 3
    if g == 4:
        return 4
    if g == 5:
        return 5
    if g <= 7:
        return 6
    if g <= 10:
        return 7
    return 8


def _bin_rel(r):
    if r <= -4:
        return 0
    if r == -3:
        return 1
    if r == -2:
        return 2
    if r == -1:
        return 3
    if r == 0:
        return 4
    if r == 1:
        return 5
    if r == 2:
        return 6
    if r == 3:
        return 7
    return 8


def _cap(v, n):
    return v if v < n else n


def _recent_stats(log, t):
    l4 = l8 = o8 = m8 = 0
    resp_n = 0
    last_msg = None
    last_ord = None
    ever_o = 0
    for e in log:
        dt = t - e[0]
        if dt <= 0:
            continue
        if e[2]:
            ever_o = 1
            if last_ord is None or e[0] > last_ord:
                last_ord = e[0]
            if dt <= 8:
                o8 += 1
        if e[3]:
            if last_msg is None or e[0] > last_msg:
                last_msg = e[0]
            if dt <= 8:
                m8 += 1
                if e[1]:
                    resp_n += 1
        if e[1]:
            if dt <= 4:
                l4 += 1
            if dt <= 8:
                l8 += 1
    if m8 == 0:
        resp = 0
    else:
        q = resp_n / float(m8)
        resp = 1 if q < 0.34 else (2 if q < 0.67 else 3)
    if last_msg is None:
        bmsg = 0
    else:
        d = t - last_msg
        bmsg = 1 if d <= 2 else (2 if d <= 4 else (3 if d <= 8 else 4))
    if last_ord is None:
        bord = 0
    else:
        d = t - last_ord
        bord = 1 if d <= 2 else (2 if d <= 4 else (3 if d <= 8 else 4))
    return (_cap(l4, 4), _cap(l8, 8), _cap(o8, 3), _cap(m8, 4), resp,
            bmsg, bord, ever_o)


def _context(work, last, prog, until, auth, contact, t, latest, update,
             rival, log):
    if last is None or last < -50 or last > t:
        since = 20
    else:
        since = t - last
    rel = -99 if until is None or until < -50 else until - t
    active = 1 if rel >= 0 else 0
    expired = 0 if active else 1
    gap = latest - prog
    if gap < 0:
        gap = 0
    st = _recent_stats(log, t)
    return (work, active, expired, _bin_rel(rel), _bin_since(since),
            _bin_gap(gap), 1 if update else 0, 1 if rival else 0,
            st[0], st[1], st[2], st[3], st[4], _cap(prog // 5, 10),
            1 if auth else 0, 1 if contact else 0, st[5], st[6], st[7],
            ((t + 15) & 3))


def _base_features(c):
    x = _BASE_CACHE.get(c)
    if x is not None:
        return x
    x = [_BIAS]
    for i, v in enumerate(c):
        _add(x, ("c", i, v))
    _add(x, ("cw", c[C_WORK], c[C_UPD]))
    _add(x, ("cr", c[C_WORK], c[C_RIVAL]))
    _add(x, ("gu", c[C_GAP], c[C_UPD]))
    _add(x, ("sa", c[C_SINCE], c[C_ACTIVE]))
    _add(x, ("er", c[C_EXPIRED], c[C_REL]))
    _add(x, ("lm", c[C_L8], c[C_M8]))
    _add(x, ("oe", c[C_O8], c[C_EXPIRED]))
    _add(x, ("ww", c[C_WEEK], c[C_WORK]))
    x = tuple(x)
    if len(_BASE_CACHE) > 60000:
        _BASE_CACHE.clear()
    _BASE_CACHE[c] = x
    return x


def _action_features(c, a):
    key = (c, a)
    x = _ACTION_CACHE.get(key)
    if x is not None:
        return x
    msg, release, trial, disc, offer, unknown = a
    x = []
    if msg:
        _add(x, _A_MSG)
    if offer:
        _add(x, _A_OFFER)
    if unknown:
        _add(x, _A_UNKNOWN)
    if release == 1:
        _add(x, _A_REL)
    elif release == 2:
        _add(x, _A_REL_UNKNOWN)
    if trial:
        _add(x, _A_TRIAL)
    if disc:
        _add(x, _A_DISC)
        if disc <= 3:
            _add(x, _A_D1)
        elif disc <= 8:
            _add(x, _A_D2)
        elif disc <= 15:
            _add(x, _A_D3)
        elif disc <= 22:
            _add(x, _A_D4)
        else:
            _add(x, _A_D5)
    if msg and offer:
        _add(x, _A_MSG_OFFER)
    if msg:
        for i in _MSG_INTER:
            _add(x, ("im", i, c[i]))
    if offer:
        for i in _OFFER_INTER:
            _add(x, ("io", i, c[i]))
    if release == 1:
        for i in _REL_INTER:
            _add(x, ("ir", i, c[i]))
    if trial:
        for i in _TRIAL_INTER:
            _add(x, ("it", i, c[i]))
    if disc:
        for i in _DISC_INTER:
            _add(x, ("id", i, c[i]))
    x = tuple(x)
    if len(_ACTION_CACHE) > 150000:
        _ACTION_CACHE.clear()
    _ACTION_CACHE[key] = x
    return x


def _sigmoid(z):
    if z >= 0:
        if z > 35:
            return 1.0
        return 1.0 / (1.0 + math.exp(-z))
    if z < -35:
        return 0.0
    ez = math.exp(z)
    return ez / (1.0 + ez)


class _Model(object):
    def __init__(self, regression=False):
        self.w = [0.0] * len(_FKEYS)
        self.regression = regression

    def _ensure(self):
        n = len(_FKEYS)
        if len(self.w) < n:
            self.w.extend([0.0] * (n - len(self.w)))

    def score(self, x):
        self._ensure()
        w = self.w
        z = 0.0
        for i in x:
            z += w[i]
        return z

    def update(self, x, y, lr, l2=0.0005, weight=1.0):
        self._ensure()
        w = self.w
        z = 0.0
        for i in x:
            z += w[i]
        if self.regression:
            g = (z - y) * weight
        else:
            g = (_sigmoid(z) - y) * weight
        for i in x:
            w[i] -= lr * g
            if i != _BIAS and l2:
                w[i] *= (1.0 - lr * l2)


def _logit(p):
    p = max(1e-5, min(1.0 - 1e-5, p))
    return math.log(p / (1.0 - p))


def _hash01(i, t, salt=0):
    h = (i * 2654435761 + (t + 40) * 40503 + salt * 2246822519) & 0xffffffff
    h ^= h >> 15
    h = (h * 2246822519) & 0xffffffff
    h ^= h >> 13
    return (h & 0xffff) / 65536.0


# --------------------------------------------------------------------------
# Policy
# --------------------------------------------------------------------------
class _Policy(object):
    def __init__(self):
        self.ready = False
        self.round = 0
        self.listen = _Model(False)
        self.order = _Model(False)
        self.refund = _Model(False)
        self.disable = _Model(False)
        self.future = _Model(True)       # next three weeks
        self.future4 = _Model(True)      # next four weeks
        self.evlog = [[] for _ in range(N + 1)]
        self.net = {}
        self.records = {}
        self.last_base = [None] * (N + 1)
        self.last_ctx = [None] * (N + 1)
        self.last_eligible = [0] * (N + 1)
        self.last_action = [None] * (N + 1)
        self.error = None
        # Categories: 0 control, 1 continue, 2 release, 3 trial,
        # 4 discount 3, 5 discount 15.
        self.bandit = {k: [0, 0.0, 0.0] for k in range(6)}
        self.bandit_total = {k: [0, 0.0, 0.0] for k in range(6)}
        # Hand-over direct outcomes: 0 untreated, 1 ordinary message.
        self.hist_stats = {k: [0, 0.0, 0.0] for k in (0, 1)}
        # Four-week hand-over totals for the same two identifiable groups.
        self.hist_total_stats = {k: [0, 0.0, 0.0] for k in (0, 1)}
        # Low-variance binary randomized evidence: [trials, successes].
        self.listen_stats = {k: [0, 0] for k in range(6)}
        self.order_stats = {k: [0, 0] for k in range(6)}
        self.last_forced = [None] * (N + 1)
        self.forced_records = {}

    @staticmethod
    def _set_bias(model, yes, no):
        model._ensure()
        model.w[_BIAS] = _logit(float(yes) / float(yes + no))

    @staticmethod
    def _combine(stats, cats):
        n = sum(stats[k][0] for k in cats)
        sm = sum(stats[k][1] for k in cats)
        ss = sum(stats[k][2] for k in cats)
        return [n, sm, ss]

    @staticmethod
    def _difference_lcb(a, b, z=1.00):
        na, sa, ssa = a
        nb, sb, ssb = b
        if na < 30 or nb < 30:
            return None
        ma = sa / na
        mb = sb / nb
        va = max(0.0, (ssa - sa * sa / na) / max(1, na - 1))
        vb = max(0.0, (ssb - sb * sb / nb) / max(1, nb - 1))
        se = math.sqrt(va / na + vb / nb)
        return ma - mb - z * se

    def _online_lcb(self, cats, refs):
        # Prefer the four-week total once enough delayed labels exist.
        for stats in (self.bandit_total, self.bandit):
            a = self._combine(stats, cats)
            b = self._combine(stats, refs)
            if a[0] >= 24 and b[0] >= 24:
                return self._difference_lcb(a, b)
        return None

    def _historical_lcb(self):
        for stats in (self.hist_total_stats, self.hist_stats):
            a = stats[1]
            b = stats[0]
            if a[0] >= 80 and b[0] >= 80:
                return self._difference_lcb(a, b)
        return None

    @staticmethod
    def _binary_lcb(stats, cat, ref=0, z=1.0):
        a = stats[cat]
        b = stats[ref]
        if a[0] < 24 or b[0] < 24:
            return None
        pa = a[1] / float(a[0])
        pb = b[1] / float(b[0])
        se = math.sqrt(pa * (1.0 - pa) / a[0] +
                       pb * (1.0 - pb) / b[0])
        return pa - pb - z * se

    def _category_lcb(self, cat):
        online = self._online_lcb((cat,), (0,))
        if online is not None:
            # Small online samples are noisy.  Until both arms are reasonably
            # large, retain a positive hand-over prior; afterwards online
            # randomized evidence is authoritative.
            n_online = min(self.bandit[cat][0], self.bandit[0][0])
            if n_online >= 80:
                return online
        # Historical rows do not identify message theme or benefit type.  They
        # are used only as a conservative prior for free plain messages and
        # are superseded as soon as online evidence is sufficiently large.
        if cat in (1, 2):
            h = self._historical_lcb()
            if h is not None and h > 15.0:
                return h
        return None

    def _evidence_lcb(self, cats, refs):
        if len(cats) == 1 and refs == (0,):
            return self._category_lcb(cats[0])
        return self._online_lcb(cats, refs)

    def _action_allowed(self, a):
        if a[2]:
            cat = 3
        elif a[3] == 3:
            cat = 4
        elif a[3] == 15:
            cat = 5
        elif a[3]:
            return False
        else:
            cat = 2 if a[1] == 1 else 1
        lift = self._category_lcb(cat)
        plain_signal = None
        if cat in (1, 2):
            ll = self._binary_lcb(self.listen_stats, cat)
            oo = self._binary_lcb(self.order_stats, cat)
            signals = [q for q in (ll, oo) if q is not None]
            if signals:
                plain_signal = max(signals)
        if (lift is None or lift <= 0.0) and not (
                plain_signal is not None and plain_signal > 0.012):
            return False
        if a[2] or a[3]:
            # A costly benefit must also beat an ordinary message using
            # online evidence only.
            edge = self._online_lcb((cat,), (1, 2))
            if edge is None or edge <= 0.0:
                return False
        return True

    # ----- historical data ------------------------------------------------
    def _history(self, obs):
        listeners = obs.get("listeners") or []
        cur = {}
        for r in listeners:
            try:
                cur[int(r[0])] = r
            except (TypeError, ValueError, IndexError):
                pass
        cal = {}
        for r in obs.get("past_calendar") or []:
            try:
                cal[int(r[0])] = r
            except (TypeError, ValueError, IndexError):
                pass
        by_id = [[] for _ in range(N + 1)]
        for r in obs.get("history") or []:
            try:
                i = int(r[0])
                if 1 <= i <= N:
                    by_id[i].append(r)
            except (TypeError, ValueError, IndexError):
                pass
        for i in range(1, N + 1):
            by_id[i].sort(key=lambda q: int(q[1]))

        latest = {}
        update = {}
        rival = {}
        prev = None
        for t in WEEKS:
            q = cal.get(t)
            if q is None:
                latest[t] = (1, 1)
                update[t] = (0, 0)
                rival[t] = (0, 0)
                continue
            lt = (int(q[1]), int(q[2]))
            latest[t] = lt
            if prev is None:
                up = (1 if lt[0] > 1 else 0, 1 if lt[1] > 1 else 0)
            else:
                up = (1 if lt[0] > prev[0] else 0,
                      1 if lt[1] > prev[1] else 0)
            update[t] = up
            rival[t] = (int(q[3]), int(q[4]))
            prev = lt

        examples = []
        counts = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        for i in range(1, N + 1):
            rows = by_id[i]
            row_at = {}
            net = [0] * 16
            pos = []
            orders = []
            disables = []
            for r in rows:
                t = int(r[1])
                if t < -15 or t > 0:
                    continue
                row_at[t] = r
                ep = int(r[2])
                paid = int(r[4])
                refund = int(r[5])
                if ep > 0:
                    net[t + 15] -= 45
                    pos.append((t, ep))
                if paid > 0 and not refund:
                    net[t + 15] += 96 * paid
                    orders.append(t)
                if int(r[6]):
                    disables.append(t)
            self.net[i] = net
            cr = cur.get(i)
            if cr is None:
                continue
            work = int(cr[1])
            cur_last = int(cr[2])
            cur_prog = int(cr[3])
            cur_until = int(cr[4])
            cur_auth = int(cr[5])

            # Initial progress before the hand-over window.
            if pos and any(q[1] >= cur_prog for q in pos):
                # Progress may also be replayed.  If no historical event ever
                # reaches the final progress, that progress was already held
                # before the hand-over window.
                initial_prog = max(1, min(cur_prog, max(
                    cur_prog - len(pos), pos[0][1] - 1)))
            else:
                initial_prog = max(1, cur_prog)
            # Initial membership before the first observed order.
            if orders:
                first_order = orders[0]
                if cur_until >= first_order:
                    initial_until = min(cur_until, first_order - 1)
                else:
                    initial_until = cur_until
            else:
                initial_until = cur_until
            initial_auth = 1 if disables and cur_auth == 0 else cur_auth

            # State arrays are indexed by week -15 .. 0.
            last_state = [-99] * 16
            prog_state = [1] * 16
            until_state = [-99] * 16
            auth_state = [0] * 16
            p_index = 0
            max_ep = 0
            u = initial_until
            au = initial_auth
            for k, t in enumerate(WEEKS):
                while p_index < len(pos) and pos[p_index][0] < t:
                    if pos[p_index][1] > max_ep:
                        max_ep = pos[p_index][1]
                    p_index += 1
                if max_ep:
                    last_state[k] = max(q[0] for q in pos if q[0] < t)
                    prog_state[k] = max_ep
                else:
                    last_state[k] = cur_last if cur_last < t else -99
                    prog_state[k] = initial_prog
                until_state[k] = u
                auth_state[k] = au
                r = row_at.get(t)
                if r is not None:
                    ep = int(r[2])
                    paid = int(r[4])
                    if ep > 0:
                        # The event's episode is the episode reached.
                        if ep > max_ep:
                            max_ep = ep
                    if paid > 0 and not int(r[5]):
                        if u < t + 3:
                            u = t + 3
                    if int(r[6]):
                        au = 0

            # Include costs of contacts occurring in the future label window.
            # A no-order, expired, listening offer is the observable signature
            # of a historical trial; other offer rows remain unknown offers.
            for k, t in enumerate(WEEKS):
                r = row_at.get(t)
                if r is None or not int(r[3]):
                    continue
                net[k] -= 38
                # Trial cost is not identifiable in hand-over history.

            # Make a chronological behavioural log and training examples.
            log = []
            for k, t in enumerate(WEEKS):
                r = row_at.get(t)
                eligible = bool(auth_state[k] and (
                    t - last_state[k] >= 2 or
                    (r is not None and int(r[3]) > 0)))
                if eligible:
                    # Direct hand-over evidence.  Offer messages are excluded
                    # because their exact benefit is not identifiable.
                    hcat = None
                    if r is None or int(r[3]) == 0:
                        hcat = 0
                    elif int(r[3]) == 1:
                        hcat = 1
                    if hcat is not None:
                        if r is None:
                            hy = 0.0
                        else:
                            hy = (-45.0 if int(r[2]) > 0 else 0.0)
                            if int(r[4]) > 0 and not int(r[5]):
                                hy += 96.0 * int(r[4])
                            if hcat == 1:
                                hy -= 38.0
                        hs = self.hist_stats[hcat]
                        hs[0] += 1
                        hs[1] += hy
                        hs[2] += hy * hy
                        # Weeks -15..-4 have a fully observed four-week
                        # follow-up inside the hand-over window.
                        if k <= 11:
                            hy4 = float(sum(net[k:k + 4]))
                            ht = self.hist_total_stats[hcat]
                            ht[0] += 1
                            ht[1] += hy4
                            ht[2] += hy4 * hy4
                    if r is None:
                        keep = _hash01(i, t, 1) < 0.20
                        msg = 0
                    else:
                        msg = int(r[3])
                        # Keep every treatment row.  Keep a stratified sample
                        # of *all* untreated rows (including natural listens
                        # and orders) and restore its prevalence with weights.
                        keep = bool(msg) or _hash01(i, t, 1) < 0.20
                    weight = 1.0 if msg else 5.0
                    if keep:
                        if r is None:
                            ep = paid = refund = dis = 0
                        else:
                            ep = int(r[2])
                            paid = int(r[4])
                            refund = int(r[5])
                            dis = int(r[6])
                        if msg == 2:
                            if 0 < paid < 29:
                                a = (1, 2, 0, 29 - paid, 1, 0)
                            elif paid == 0 and ep > 0 and until_state[k] < t:
                                # This can be either a trial or an unused
                                # discount; keep it explicitly ambiguous.
                                a = (1, 2, 0, 0, 1, 1)
                            else:
                                a = (1, 2, 0, 0, 1, 1)
                        elif msg:
                            a = (1, 2, 0, 0, 0, 0)
                        else:
                            a = (0, 0, 0, 0, 0, 0)
                        c = _context(work, last_state[k], prog_state[k],
                                     until_state[k], auth_state[k], 1, t,
                                     latest[t][work], update[t][work],
                                     rival[t][work], log)
                        b = _base_features(c)
                        yl = 1.0 if ep > 0 else 0.0
                        yo = 1.0 if paid > 0 else 0.0
                        yf = yf4 = None
                        if t <= -3:
                            yf = (net[k + 1] + net[k + 2] + net[k + 3]) / 1000.0
                            yf = max(-1.0, min(5.0, yf))
                        if t <= -4:
                            yf4 = (net[k + 1] + net[k + 2] + net[k + 3]
                                   + net[k + 4]) / 1000.0
                            yf4 = max(-1.0, min(6.0, yf4))
                        examples.append((c, b, a, yl, yo,
                                         1.0 if refund else 0.0,
                                         1.0 if dis else 0.0, yf, yf4,
                                         weight))
                        counts[0] += weight * yl
                        counts[1] += weight
                        counts[2] += weight * yo
                        counts[3] += weight * (1.0 if refund else 0.0)
                        counts[4] += weight * (1.0 if dis else 0.0)
                        counts[5] += weight
                if r is not None:
                    ep = int(r[2])
                    paid = int(r[4])
                    msg = int(r[3])
                    if ep > 0 or paid > 0 or msg or int(r[6]):
                        log.append((t, 1 if ep > 0 else 0,
                                    1 if paid > 0 else 0,
                                    1 if msg else 0, int(r[5]), int(r[6]),
                                    0, 0, 0, 1 if msg == 2 else 0,
                                    paid))
            self.evlog[i] = log

        # The current listener list is also represented in the behavioural
        # log only through events; the snapshot is used directly at decision.
        self._set_bias(self.listen, counts[0] + 1.0,
                       counts[1] - counts[0] + 1.0)
        self._set_bias(self.order, counts[2] + 1.0,
                       counts[1] - counts[2] + 1.0)
        self._set_bias(self.refund, counts[3] + 1.0,
                       counts[2] - counts[3] + 1.0)
        self._set_bias(self.disable, counts[4] + 1.0,
                       counts[1] - counts[4] + 1.0)

        rnd = random.Random(20240607)
        rnd.shuffle(examples)
        # Bound work on unusually event-dense markets while retaining every
        # reasonably sized treatment group and a large weighted control set.
        max_examples = 34000
        if len(examples) > max_examples:
            treated = [e for e in examples if e[2][0]]
            control = [e for e in examples if not e[2][0]]
            examples = treated[:14000] + control[:20000]
            rnd.shuffle(examples)
        deadline = getattr(self, "deadline", None)
        for epoch in range(2):
            if deadline is not None and time.monotonic() > deadline:
                break
            lr = 0.045 if epoch == 0 else 0.025
            for n, (c, b, a, yl, yo, yr, yd, yf, yf4, wt) in enumerate(examples):
                if deadline is not None and (n & 255) == 0 and time.monotonic() > deadline:
                    break
                x = b + _action_features(c, a)
                self.listen.update(x, yl, lr, 0.0007, wt)
                self.order.update(x, yo, lr, 0.0007, wt)
                self.disable.update(x, yd, lr, 0.0007, wt)
                if yo:
                    self.refund.update(x, yr, lr, 0.0007, wt)
                if yf is not None:
                    self.future.update(x, yf, 0.018, 0.001, wt * 0.6)
                if yf4 is not None:
                    self.future4.update(x, yf4, 0.018, 0.001, wt * 0.6)
        self.ready = True

    # ----- online feedback -------------------------------------------------
    def _feedback(self, obs):
        events = obs.get("events") or []
        emap = {}
        for r in events:
            try:
                emap[int(r[0])] = r
            except (TypeError, ValueError, IndexError):
                pass
        week = self.round
        net = [0] * (N + 1)
        rows = []
        for i in range(1, N + 1):
            r = emap.get(i)
            if r is None:
                # Only sent messages and valid listens create event rows.
                # Absence therefore means no delivered action this week.
                a = (0, 0, 0, 0, 0, 0)
                ep = paid = refund = dis = 0
            else:
                sent = int(r[1])
                if sent:
                    a = (1, int(r[2]), int(r[3]), int(r[4]),
                         1 if (int(r[3]) or int(r[4])) else 0, 0)
                else:
                    a = (0, 0, 0, 0, 0, 0)
                ep = int(r[5])
                paid = int(r[7])
                refund = int(r[8])
                dis = int(r[9])
            if ep > 0:
                net[i] -= 45
            if paid > 0 and not refund:
                net[i] += 96 * paid
            if r is not None and int(r[1]):
                net[i] -= 38
                if int(r[3]):
                    net[i] -= 165
            forced_cat = self.last_forced[i]
            if forced_cat is not None and self.last_eligible[i]:
                # Use the delivered action; an absent event means control.
                cat = 0
                if r is not None and int(r[1]):
                    if int(r[3]):
                        cat = 3
                    elif int(r[4]) == 3:
                        cat = 4
                    elif int(r[4]) == 15:
                        cat = 5
                    else:
                        cat = 2 if int(r[2]) else 1
                st = self.bandit[cat]
                self.listen_stats[cat][0] += 1
                self.listen_stats[cat][1] += 1 if ep > 0 else 0
                self.order_stats[cat][0] += 1
                self.order_stats[cat][1] += 1 if paid > 0 else 0
                # Evidence-only winsorization: rare 29-yuan orders otherwise
                # dominate variance for many weeks.  Actual settlement is
                # untouched; clipping merely makes the confidence bound more
                # stable and conservative about upside.
                y = max(-260.0, min(420.0, float(net[i])))
                st[0] += 1
                st[1] += y
                st[2] += y * y
            if self.last_eligible[i] and self.last_ctx[i] is not None:
                c = self.last_ctx[i]
                b = self.last_base[i]
                rows.append((c, b, a, 1.0 if ep > 0 else 0.0,
                             1.0 if paid > 0 else 0.0,
                             1.0 if refund else 0.0,
                             1.0 if dis else 0.0))
            if r is not None and (ep > 0 or paid > 0 or int(r[1]) or dis):
                self.evlog[i].append((week, 1 if ep > 0 else 0,
                                      1 if paid > 0 else 0,
                                      1 if int(r[1]) else 0,
                                      refund, dis, int(r[3]), int(r[2]),
                                      int(r[4]), 1 if (int(r[3]) or int(r[4])) else 0,
                                      paid))
        self.net[week] = net
        for _ in range(2):
            for c, b, a, yl, yo, yr, yd in rows:
                x = b + _action_features(c, a)
                self.listen.update(x, yl, 0.014, 0.0010)
                self.order.update(x, yo, 0.014, 0.0010)
                self.disable.update(x, yd, 0.010, 0.0020)
                if yo:
                    self.refund.update(x, yr, 0.014, 0.0010)
        # Four-week totals for independently randomized actions.
        s = self.round - 3
        if s in self.forced_records and all((s + k) in self.net for k in (0, 1, 2, 3)):
            recs = self.forced_records.pop(s)
            for i, cat in recs:
                y = float(self.net[s][i] + self.net[s + 1][i] +
                          self.net[s + 2][i] + self.net[s + 3][i])
                y = max(-500.0, min(700.0, y))
                st = self.bandit_total[cat]
                st[0] += 1
                st[1] += y
                st[2] += y * y

        # A three-week future label for an earlier action is now observable.
        s = self.round - 3
        if s in self.records and all((s + k) in self.net for k in (1, 2, 3)):
            n1, n2, n3 = self.net[s + 1], self.net[s + 2], self.net[s + 3]
            for i, c, b, a in self.records[s]:
                y = (n1[i] + n2[i] + n3[i]) / 1000.0
                y = max(-1.0, min(5.0, y))
                self.future.update(b + _action_features(c, a), y, 0.005,
                                   0.003, 0.35)
        s = self.round - 4
        if s in self.records and all((s + k) in self.net for k in (1, 2, 3, 4)):
            n1, n2 = self.net[s + 1], self.net[s + 2]
            n3, n4 = self.net[s + 3], self.net[s + 4]
            for i, c, b, a in self.records[s]:
                y = (n1[i] + n2[i] + n3[i] + n4[i]) / 1000.0
                y = max(-1.0, min(6.0, y))
                self.future4.update(b + _action_features(c, a), y, 0.005,
                                    0.003, 0.35)

    # ----- weekly decision -------------------------------------------------
    def _choose(self, obs):
        rows = obs.get("listeners") or []
        cur = {}
        for r in rows:
            try:
                cur[int(r[0])] = r
            except (TypeError, ValueError, IndexError):
                pass
        t = int(obs.get("round", 1))
        latest = obs.get("latest") or [1, 1]
        updates = obs.get("updates") or [False, False]
        rivals = obs.get("rival_releases") or [False, False]
        groups = {}
        seen = set()
        base_store = [None] * (N + 1)
        ctx_store = [None] * (N + 1)
        eligible = [0] * (N + 1)
        candidates = []
        for i in range(1, N + 1):
            r = cur.get(i)
            if r is None:
                continue
            try:
                work = int(r[1]); last = int(r[2]); prog = int(r[3])
                until = int(r[4]); auth = int(r[5]); contact = int(r[6])
                c = _context(work, last, prog, until, auth, contact, t,
                             int(latest[work]), bool(updates[work]),
                             bool(rivals[work]), self.evlog[i])
            except (TypeError, ValueError, IndexError):
                continue
            b = _base_features(c)
            base_store[i] = b
            ctx_store[i] = c
            if auth and contact:
                eligible[i] = 1
                candidates.append(i)
                groups.setdefault(c, []).append(i)

        self.listen._ensure(); self.order._ensure(); self.refund._ensure()
        self.disable._ensure(); self.future._ensure(); self.future4._ensure()
        selected = {}
        selected_value = {}
        forced = set()
        choose_deadline = getattr(self, "choose_deadline", None)
        # Absolute wall-clock guard.  Contexts not scored before the deadline
        # are deliberately left without speculative contact.
        for nctx, (c, ids) in enumerate(groups.items()):
            if (choose_deadline is not None and (nctx & 7) == 0 and
                    time.monotonic() > choose_deadline):
                break
            b = _base_features(c)
            bl = self.listen.score(b)
            bo = self.order.score(b)
            br = self.refund.score(b)
            bd = self.disable.score(b)
            bf = self.future.score(b)
            bf4 = self.future4.score(b)
            active = c[C_ACTIVE]
            # Natural (no-contact) outcome.  Only the difference from this
            # baseline is incremental and therefore scoreable.
            p0l = _sigmoid(bl)
            p0o = _sigmoid(bo)
            p0r = _sigmoid(br)
            p0d = _sigmoid(bd)
            if active:
                p0o = 0.0
            immediate0 = p0o * (1.0 - p0r) * 96.0 * 29.0 - p0l * 45.0
            acts = []
            for rel in (0, 1):
                acts.append((1, rel, 0, 0, 0, 0))
                if not active:
                    acts.append((1, rel, 1, 0, 1, 0))
                    for d in (3, 15):
                        acts.append((1, rel, 0, d, 1, 0))
            best = None
            bestv = 0.0
            for a in acts:
                af = _action_features(c, a)
                pl = _sigmoid(bl + self.listen.score(af))
                po = _sigmoid(bo + self.order.score(af))
                pr = _sigmoid(br + self.refund.score(af))
                pd = _sigmoid(bd + self.disable.score(af))
                if a[2] or active:
                    # A trial is free listening and contractually cannot
                    # create a membership order in the same week; active
                    # members do not open a new period early.
                    po = 0.0
                f = self.future.score(af)
                f4 = self.future4.score(af)
                v = -38.0
                if a[2] and c[C_EXPIRED]:
                    v -= 165.0
                if not a[2]:
                    v += po * (1.0 - pr) * 96.0 * (29 - a[3])
                v -= pl * 45.0
                v -= immediate0
                # Opt-out destroys later contact options; charge only the
                # incremental probability over natural opt-out.
                v -= max(0.0, pd - p0d) * 400.0
                # Future labels are policy-dependent and noisy.  Shrink and
                # clip their treatment effect to prevent feedback explosions.
                # The future model is linear.  Its treatment effect is the
                # score of the action-only feature vector; subtracting the
                # context-only score would confuse natural future value with
                # treatment value.
                df = (0.45 * f + 0.55 * f4) * 1000.0
                df = max(-250.0, min(350.0, df))
                v += 0.70 * df
                # Weak domain prior, deliberately dominated by learned data.
                if a[1] and c[C_UPD] and c[C_GAP] > 0:
                    v += 5.0
                if a[1] and not c[C_UPD]:
                    v -= 2.0
                # Benefits need a clear edge over the same free message.  This
                # protects against observational selection bias in history.
                if a[2]:
                    v -= 90.0
                elif a[3]:
                    v -= 30.0 + 6.0 * a[3]
                if v > bestv:
                    bestv = v
                    best = a
            if best is not None and (bestv < 12.0 or
                                     not self._action_allowed(best)):
                best = None
                bestv = 0.0
                # Re-evaluate only free themes; benefits remain gated.
                for a in acts:
                    if a[2] or a[3]:
                        continue
                    af = _action_features(c, a)
                    pl = _sigmoid(bl + self.listen.score(af))
                    po = 0.0 if active else _sigmoid(
                        bo + self.order.score(af))
                    pr = _sigmoid(br + self.refund.score(af))
                    pd = _sigmoid(bd + self.disable.score(af))
                    f = self.future.score(af)
                    f4 = self.future4.score(af)
                    v = -38.0 + po * (1.0 - pr) * 96.0 * 29.0
                    v -= pl * 45.0 + immediate0
                    v -= max(0.0, pd - p0d) * 400.0
                    df = max(-250.0, min(350.0,
                                         (0.45 * f + 0.55 * f4) * 1000.0))
                    v += 0.70 * df
                    if a[1] and c[C_UPD] and c[C_GAP] > 0:
                        v += 5.0
                    if a[1] and not c[C_UPD]:
                        v -= 2.0
                    if v > bestv and self._action_allowed(a):
                        bestv = v
                        best = a
            if best is not None:
                for i in ids:
                    selected[i] = best
                    selected_value[i] = bestv

        # Independent, bounded exploration.  Randomisation does not depend on
        # model scores, so the weekly feedback identifies causal effects.
        # It is deliberately small: a pure control stratum, plain messages
        # with both themes, and a rarer benefit stratum among expired users.
        self.last_forced = [None] * (N + 1)
        forced_week = []
        if candidates:
            p_control = 0.016 if t <= 4 else 0.009
            p_plain = 0.022 if t <= 4 else 0.012
            p_benefit = 0.0032 if t <= 3 else (0.0022 if t <= 5 else 0.0012)
            cap_control = 130 if t <= 4 else 80
            cap_plain = 170 if t <= 4 else 105
            cap_benefit = 27 if t <= 3 else (21 if t <= 5 else 15)
            n_control = n_plain = n_benefit = 0
            for ni, i in enumerate(candidates):
                if (choose_deadline is not None and (ni & 127) == 0 and
                        time.monotonic() > choose_deadline + 0.08):
                    break
                h = _hash01(i, t, 21)
                c = ctx_store[i]
                if h < p_control and n_control < cap_control:
                    selected.pop(i, None)
                    selected_value.pop(i, None)
                    self.last_forced[i] = 0
                    forced_week.append((i, 0))
                    n_control += 1
                    continue
                if h < p_control + p_plain and n_plain < cap_plain:
                    rel = 1 if _hash01(i, t, 22) < 0.5 else 0
                    selected[i] = (1, rel, 0, 0, 0, 0)
                    selected_value[i] = 1.0
                    forced.add(i)
                    self.last_forced[i] = 2 if rel else 1
                    forced_week.append((i, 2 if rel else 1))
                    n_plain += 1
                    continue
                if (c[C_EXPIRED] and h > 1.0 - p_benefit and
                        n_benefit < cap_benefit):
                    rel = 1 if _hash01(i, t, 23) < 0.5 else 0
                    q = _hash01(i, t, 24)
                    if q < 0.34:
                        selected[i] = (1, rel, 1, 0, 1, 0)
                    elif q < 0.67:
                        selected[i] = (1, rel, 0, 3, 1, 0)
                    else:
                        selected[i] = (1, rel, 0, 15, 1, 0)
                    selected_value[i] = 1.0
                    forced.add(i)
                    cat = 3 if q < 0.34 else (4 if q < 0.67 else 5)
                    self.last_forced[i] = cat
                    forced_week.append((i, cat))
                    n_benefit += 1

        # Evidence-scaled exposure caps.  A barely positive confidence bound
        # opens only a small fraction of the eventual volume; a large bound
        # opens the full cap.  Random exploration rows are always retained.
        base_caps = {
            1: (500, 1100, 1800, 2600, 3400, 4200, 5000, 5000),
            2: (500, 1100, 1800, 2600, 3400, 4200, 5000, 5000),
            3: (40, 70, 100, 140, 180, 220, 260, 260),
            4: (120, 220, 340, 480, 620, 760, 900, 900),
            5: (120, 220, 340, 480, 620, 760, 900, 900),
        }
        for cat in (1, 2, 3, 4, 5):
            lift = self._evidence_lcb((cat,), (0,))
            # A statistically positive randomized order-rate lift is a
            # low-variance signal for free messages.  Convert it to fen using
            # the net value of one full-price order; listening alone never
            # opens volume because it also incurs royalty cost.
            if cat in (1, 2):
                oq = self._binary_lcb(self.order_stats, cat)
                enough = (self.order_stats[cat][0] >= 80 and
                          self.order_stats[0][0] >= 80)
                # Require the randomized net outcome to point in the same
                # direction; an order-rate blip alone is not enough to open
                # model-ranked volume.
                nq = self._difference_lcb(self.bandit[cat],
                                          self.bandit[0], 0.0)
                if (enough and oq is not None and oq > 0.006 and
                        nq is not None and nq > 0.0):
                    lift = max(lift if lift is not None else -1.0e9,
                               oq * 2784.0)
            if lift is None or lift <= 0.0:
                scale = 0.0
            else:
                scale = min(1.0, 0.18 + lift / 90.0)
            cap = int(base_caps[cat][t - 1] * scale)
            arr = []
            for i, a in selected.items():
                if i in forced:
                    continue
                if a[2]:
                    k = 3
                elif a[3] == 3:
                    k = 4
                elif a[3] == 15:
                    k = 5
                else:
                    k = 2 if a[1] == 1 else 1
                if k == cat:
                    arr.append(i)
            arr.sort(key=lambda i: selected_value.get(i, -1.0), reverse=True)
            for i in arr[cap:]:
                selected.pop(i, None)
                selected_value.pop(i, None)

        # Store the exact action and context for next week's feedback and for
        # delayed future-value labels.
        self.last_base = base_store
        self.last_ctx = ctx_store
        self.last_eligible = eligible
        self.last_action = [None] * (N + 1)
        records = []
        for i in candidates:
            a = selected.get(i)
            if a is None:
                a = (0, 0, 0, 0, 0, 0)
            self.last_action[i] = a
            records.append((i, ctx_store[i], base_store[i], a))
        self.records[t] = records
        self.forced_records[t] = forced_week

        out = {}
        for i, a in selected.items():
            if a is None or not a[0] or i in seen:
                continue
            seen.add(i)
            out.setdefault(a, []).append(i)
        batches = []
        for a in sorted(out, key=lambda q: (q[1], q[2], q[3], q[0])):
            ids = sorted(out[a])
            if not ids:
                continue
            batches.append({"ids": [int(i) for i in ids],
                           "message": "release" if a[1] else "continue",
                           "trial": bool(a[2]),
                           "discount_yuan": int(a[3])})
        return {"batches": batches}

    def decide(self, obs):
        try:
            r = int(obs.get("round", 1))
            if r == 1 and self.round > 1:
                self.__init__()
            started = time.monotonic()
            self.deadline = started + 0.70
            self.choose_deadline = started + 1.55
            if not self.ready:
                self._history(obs)
            else:
                self._feedback(obs)
            self.round = r
            return self._choose(obs)
        except Exception as exc:
            self.error = repr(exc)
            return {"batches": []}


def c_expired(c):
    return bool(c[C_EXPIRED])


_POLICY = _Policy()


def decide(observation):
    return _POLICY.decide(observation)
