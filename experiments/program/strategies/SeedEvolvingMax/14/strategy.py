#!/usr/bin/env python3
"""Adaptive recall policy for the serialized-audience task (stdlib only)."""
import math
import random

MEM = {}
ID_MAX = 10000
WEEKS = list(range(-15, 1))


def _logit(p):
    p = min(0.9995, max(0.0005, p))
    return math.log(p / (1.0 - p))


def _sigmoid(z):
    if z < -12:
        return 0.000006
    if z > 12:
        return 0.999994
    return 1.0 / (1.0 + math.exp(-z))


def _bucket(v, cuts):
    for i, c in enumerate(cuts):
        if v <= c:
            return i
    return len(cuts)


def _new_array(value=0):
    return [value] * (ID_MAX + 1)


def _reset(obs):
    m = {
        "week": 0,
        "work": [0] * (ID_MAX + 1),
        "hlist": _new_array(), "hmsg": _new_array(), "hpromo": _new_array(),
        "hord": _new_array(), "hdisc": _new_array(), "hrefund": _new_array(),
        "hmr": _new_array(), "hmo": _new_array(), "hopt": _new_array(),
        "last_sent": _new_array(-99), "campmsg": _new_array(),
        "last_listen": _new_array(-99), "last_order_week": _new_array(-99),
        "Wl": {}, "Wo": {}, "Vo": {}, "Vl": {},
        "base_l": {}, "base_o": {}, "future": {},
        "opt_n": 1000.0, "opt_y": 1.0,
        "active_n": 1.0, "active_y": 0.7,
        "trial_cost": 165.0, "delay": {"trial": [0.0, 0.0], "control": [0.0, 0.0]},
        "pending": None, "fcache": {}, "older_pending": None,
        "rng": random.Random(731942),
        "last_error": "",
    }
    MEM.clear()
    MEM.update(m)

    listeners = obs.get("listeners", [])
    for row in listeners:
        i = int(row[0])
        if 1 <= i <= ID_MAX:
            MEM["work"][i] = int(row[1])

    # Calendar and history are read once. Missing rows mean no event.
    cal = {}
    prev_latest = [1, 1]
    for row in obs.get("past_calendar", []) or []:
        w = int(row[0])
        l0, l1 = int(row[1]), int(row[2])
        r0, r1 = int(row[3]), int(row[4])
        upd0 = 1 if l0 > prev_latest[0] else 0
        upd1 = 1 if l1 > prev_latest[1] else 0
        if w == -15:
            upd0 = upd1 = 0
        cal[w] = (l0, l1, r0, r1, upd0, upd1)
        prev_latest = [l0, l1]

    by_week = {w: {} for w in WEEKS}
    history_count = len(obs.get("history", []) or [])
    MEM["history_count"] = history_count
    opted_hist = set()
    for row in obs.get("history", []) or []:
        try:
            i, w = int(row[0]), int(row[1])
        except Exception:
            continue
        if not (1 <= i <= ID_MAX and -15 <= w <= 0):
            continue
        by_week[w][i] = row
        if int(row[6]) == 1:
            opted_hist.add(i)

    auth = [1] * (ID_MAX + 1)
    # If already unauthorized and no revocation appears in the window, it predates it.
    for row in listeners:
        i = int(row[0])
        if int(row[5]) == 0 and i not in opted_hist:
            auth[i] = 0
    last = _new_array(-99)
    prog = _new_array()
    until = _new_array(-99)
    known_member = [0] * (ID_MAX + 1)
    MEM["last"], MEM["prog"], MEM["until"] = last, prog, until

    def features(i, w, latest, update, rival):
        work = MEM["work"][i]
        rec = w - last[i]
        rb = _bucket(rec, [2, 3, 4, 5, 7, 10, 15])
        un = latest[work] - prog[i]
        ub = _bucket(un, [0, 2, 6, 12])
        u = until[i]
        if not known_member[i] and u < -50:
            mb = 7  # pre-history membership state is unknown
        elif u < -50:
            mb = 6  # no observed order and state is known to be expired/never
            left = u - w
            mb = 0 if left <= 0 else (1 if left <= 1 else 2)
        else:
            expired = w - u
            mb = 3 if expired <= 2 else (4 if expired <= 5 else 5)
        hm = MEM["hmsg"][i]
        hl = MEM["hlist"][i]
        ho = MEM["hord"][i]
        hpromo = MEM["hpromo"][i]
        hmr = MEM["hmr"][i]
        hmo = MEM["hmo"][i]
        hdisc = MEM["hdisc"][i]
        camp = MEM["campmsg"][i]
        last_sent = MEM["last_sent"][i]
        x = [
            ("1", 1.0), ("w%d" % work, 1.0),
            ("r%d" % rb, 1.0), ("u%d" % ub, 1.0), ("m%d" % mb, 1.0),
            ("hl", min(2.5, hl / 8.0)),
            ("ho", min(2.5, ho / 3.0)),
            ("hm", min(2.5, hm / 8.0)),
            ("hp", min(2.5, hpromo / 6.0)),
            ("mr", min(3.0, hmr / 2.0)),
            ("mo", min(3.0, hmo / 2.0)),
            ("hd", min(2.0, hdisc / 2.0)),
            ("hr", min(2.5, MEM["hrefund"][i] / 2.0)),
            ("up", float(update)), ("rv", float(rival)),
            ("uu", float(update and un > 0)),
            ("cn", min(3.0, camp)),
            ("cr", 1.0 if last_sent >= w - 1 else 0.0),
        ]
        return x, mb, rb

    def action_z(action, x=None):
        if not action or not action.get("msg"):
            return []
        release = 1.0 if action.get("release") else 0.0
        trial = 1.0 if action.get("trial") else 0.0
        d = float(action.get("d", 0)) / 10.0
        oldp = 1.0 if action.get("oldpromo") else 0.0
        # x may already be the context dictionary during offer scoring.
        vals = x if isinstance(x, dict) else dict(x or [])
        z = [
            ("M", 1.0), ("R", release), ("T", trial), ("D", d),
            ("P", oldp),
            ("Mw", vals.get("w1", 0.0)),
            ("Mu", vals.get("uu", 0.0)),
            ("Mup", release * vals.get("up", 0.0)),
            ("Muu", release * vals.get("uu", 0.0)),
            ("Mrv", release * vals.get("rv", 0.0)),
            ("Mr", vals.get("r0", 0.0) + vals.get("r1", 0.0)),
            ("Mresp", vals.get("mr", 0.0)),
            ("Mfat", vals.get("hm", 0.0) + vals.get("cn", 0.0)),
            ("Texp", trial * (1.0 - vals.get("m0", 0.0) - vals.get("m1", 0.0) - vals.get("m2", 0.0))),
            ("Dord", d * vals.get("ho", 0.0)),
            ("Ddisc", d * vals.get("hd", 0.0)),
            ("Mw0", release * vals.get("w0", 0.0)),
            ("Mr0", vals.get("r0", 0.0) + vals.get("r1", 0.0)),
            ("Mr2", vals.get("r2", 0.0) + vals.get("r3", 0.0)),
            ("Mr4", vals.get("r4", 0.0) + vals.get("r5", 0.0)),
            ("Mexp", vals.get("m3", 0.0) + vals.get("m4", 0.0) + vals.get("m5", 0.0) + vals.get("m6", 0.0)),
            ("Mnever", vals.get("m6", 0.0)),
            ("Mhist", vals.get("hl", 0.0)),
            ("Morders", vals.get("ho", 0.0)),
            ("Twork", trial * vals.get("w1", 0.0)),
            ("Tnever", trial * vals.get("m6", 0.0)),
            ("Tresp", trial * vals.get("mr", 0.0)),
            ("Dwork", d * vals.get("w1", 0.0)),
            ("Dexp", d * (vals.get("m3", 0.0) + vals.get("m4", 0.0) + vals.get("m5", 0.0) + vals.get("m6", 0.0))),
            ("Dresp", d * vals.get("mo", 0.0)),
        ]
        return z

    MEM["_features"] = features
    MEM["_action_z"] = action_z

    def dot(weights, feats):
        s = 0.0
        for k, v in feats:
            if v:
                s += weights.get(k, 0.0) * v
        return s

    def train(weights, feats, y, lr=0.06, l2=0.00001):
        p = _sigmoid(dot(weights, feats))
        err = y - p
        for k, v in feats:
            if v:
                old = weights.get(k, 0.0)
                weights[k] = old + lr * (err * v - l2 * old)

    # Sensible sparse-history priors: a few percent natural return/order.
    MEM["Wl"]["1"] = -3.2
    MEM["Wo"]["1"] = -3.6
    # Reconstruct each historical week and fit response models.
    for w in WEEKS:
        c = cal.get(w)
        if c is None:
            latest = [max(1, prev_latest[0]), max(1, prev_latest[1])]
            rival = [0, 0]
            upd = [0, 0]
        else:
            latest = [c[0], c[1]]
            rival = [c[2], c[3]]
            upd = [c[4], c[5]]
        rows = by_week[w]
        if w == -11:
            for i in range(1, ID_MAX + 1):
                known_member[i] = 1
        for i in range(1, ID_MAX + 1):
            work = MEM["work"][i]
            row = rows.get(i)
            heard = int(row[2]) if row is not None else 0
            msg = int(row[3]) if row is not None else 0
            paid = int(row[4]) if row is not None else 0
            refund = int(row[5]) if row is not None else 0
            revoke = int(row[6]) if row is not None else 0
            active_before = until[i] >= w
            eligible = w >= -13 and auth[i] == 1 and last[i] <= w - 2
            x = None
            mb = rb = 0
            if eligible:
                x, mb, rb = features(i, w, latest, upd[work], rival[work])
                retained_order = 1 if paid > 0 and refund == 0 else 0
                # Historical promised discounts are not recorded. Paid
                # amount is an outcome and must not be used as treatment d.
                a = {"msg": msg > 0, "release": False, "trial": False,
                     "d": 0, "oldpromo": msg == 2}
                feats = x + action_z(a, x)
                train(MEM["Wl"], feats, 1.0 if heard > 0 else 0.0, 0.055)
                if not active_before and known_member[i]:
                    train(MEM["Wo"], feats, float(retained_order), 0.07)
                if msg == 0 and known_member[i]:
                    key = (work, rb, mb)
                    bl = MEM["base_l"].setdefault(key, [0.0, 0.0, 0.0])
                    bl[0] += 1.0
                    bl[1] += 1.0 if heard > 0 else 0.0
                    if known_member[i]:
                        bo = MEM["base_o"].setdefault(key, [0.0, 0.0, 0.0])
                        if not active_before:
                            bo[0] += 1.0
                            bo[1] += float(retained_order)
                    # Future net contribution after this natural control week.
                    # Sufficient statistics fit F = a + bL*L + bO*O for each
                    # membership state and exact remaining horizon.
                    max_h = min(11, -w)
                    if max_h >= 1:
                        weekly = []
                        for k in range(1, max_h + 1):
                            fr = by_week.get(w + k, {}).get(i)
                            net = 0.0
                            if fr is not None:
                                fp, fref, fh = int(fr[4]), int(fr[5]), int(fr[2])
                                if fp > 0 and fref == 0:
                                    net += fp * 96.0
                                if fh > 0:
                                    net -= 45.0
                            weekly.append(net)
                        fut = 0.0
                        L = 1.0 if heard > 0 else 0.0
                        O = float(retained_order)
                        LO = L * O
                        for h, net in enumerate(weekly, 1):
                            fut += net
                            for fk in ((mb, h), (-1, h)):
                                fs = MEM["future"].setdefault(fk, [0.0] * 7)
                                fs[0] += 1.0
                                fs[1] += L
                                fs[2] += O
                                fs[3] += LO
                                fs[4] += fut
                                fs[5] += L * fut
                                fs[6] += O * fut
                if active_before:
                    MEM["active_n"] += 1.0
                    MEM["active_y"] += 1.0 if heard > 0 else 0.0
                if msg > 0:
                    MEM["opt_n"] += 1.0
                    MEM["opt_y"] += float(revoke)

            # Update state after this week's outcomes.
            if heard > 0:
                last[i] = w
                prog[i] = heard
                MEM["hlist"][i] += 1
                if msg > 0:
                    MEM["hmr"][i] += 1
                    MEM["last_listen"][i] = w
            if msg > 0:
                MEM["hmsg"][i] += 1
                MEM["last_sent"][i] = w
                if msg == 2:
                    MEM["hpromo"][i] += 1
            if paid > 0 and refund == 0:
                known_member[i] = 1
                until[i] = w + 3
                MEM["hord"][i] += 1
                if paid < 29:
                    MEM["hdisc"][i] += 1
                if msg > 0:
                    MEM["hmo"][i] += 1
            if refund:
                MEM["hrefund"][i] += 1
            if revoke:
                auth[i] = 0
                MEM["hopt"][i] += 1

    # Weak, deliberately small action priors. Online data can move all of these.
    MEM["Wl"].setdefault("Mup", 0.06)
    MEM["Wl"].setdefault("T", 0.10)
    MEM["Wl"].setdefault("Texp", 0.15)
    MEM["Wo"].setdefault("D", 0.16)
    MEM["Wo"].setdefault("Dord", 0.04)
    # Historical message effects are confounded by old targeting: shrink them.
    for k in list(MEM["Wl"]):
        if k in ("M", "R", "T", "D", "P", "Mw", "Mu", "Mup", "Mr",
                 "Mresp", "Mfat", "Texp", "Dord", "Ddisc", "Muu", "Mrv", "Mw0", "Mr0", "Mr2",
                 "Mr4", "Mexp", "Mnever", "Mhist", "Morders", "Twork", "Tnever",
                 "Tresp", "Dwork", "Dexp", "Dresp"):
            MEM["Wl"][k] *= 0.55
    for k in list(MEM["Wo"]):
        if k in ("M", "R", "T", "D", "P", "Mw", "Mu", "Mup", "Mr",
                 "Mresp", "Mfat", "Texp", "Dord", "Ddisc", "Muu", "Mrv", "Mw0", "Mr0", "Mr2",
                 "Mr4", "Mexp", "Mnever", "Mhist", "Morders", "Twork", "Tnever",
                 "Tresp", "Dwork", "Dexp", "Dresp"):
            MEM["Wo"][k] *= 0.55
    MEM["round"] = 1


def _learn_previous(obs):
    pending = MEM.get("pending")
    if not pending:
        return
    MEM["pending"] = None
    MEM["fcache"] = {}
    events = {}
    for row in obs.get("events", []) or []:
        try:
            events[int(row[0])] = row
        except Exception:
            pass
    rnd = pending["round"]
    current = {}
    for lr_row in obs.get("listeners", []) or []:
        try:
            current[int(lr_row[0])] = lr_row
        except Exception:
            pass
    # Evaluate orders in rnd-1 among cohorts acquired at rnd-2. For trial
    # recipients this is the first week in which a new membership is possible.
    older = MEM.get("older_pending")
    if older and older.get("round") == rnd - 2:
        recent_action = {}
        try:
            for rr in pending.get("records", []):
                recent_action[rr[0]] = rr[3]
        except Exception:
            pass
        for rec in older.get("records", []):
            i, xx, was_expired, aa = rec[:4]
            crow = current.get(i)
            if not was_expired or crow is None:
                continue
            ra = recent_action.get(i)
            if ra is not None and ra.get("msg"):
                continue
            is_trial = bool(aa.get("msg") and aa.get("trial"))
            is_control = not aa.get("msg")
            if not (is_trial or is_control):
                continue
            if is_control and MEM["last_order_week"][i] == rnd - 2:
                continue
            try:
                delayed = 1.0 if int(crow[4]) >= rnd + 1 else 0.0
            except Exception:
                continue
            kind = "trial" if is_trial else "control"
            st = MEM["delay"][kind]
            st[0] += 1.0
            st[1] += delayed
    lr = 0.10 if rnd <= 3 else 0.075
    for epoch in range(1):
        for rec in pending["records"]:
            i, x, was_expired = rec[:3]
            a = rec[3]
            row = events.get(i)
            sent = int(row[1]) if row is not None else 0
            if a.get("msg") and not sent:
                continue
            if a.get("msg"):
                aa = {
                    "msg": True,
                    "release": bool(int(row[2])) if row is not None else False,
                    "trial": bool(int(row[3])) if row is not None else False,
                    "d": int(row[4]) if row is not None else 0,
                }
            else:
                aa = {"msg": False}
            crow = current.get(i)
            listen = 1.0 if row is not None and int(row[5]) else 0.0
            if not listen and crow is not None:
                try:
                    listen = 1.0 if int(crow[2]) >= rnd - 1 else 0.0
                except Exception:
                    pass
            paid = int(row[7]) if row is not None else 0
            refund = int(row[8]) if row is not None else 0
            order = 1.0 if paid > 0 and refund == 0 else 0.0
            if not order and crow is not None and was_expired:
                try:
                    # A retained order in week rnd-1 extends coverage through rnd+2.
                    if int(crow[4]) >= rnd + 2:
                        order = 1.0
                        if paid <= 0:
                            paid = 29
                except Exception:
                    pass
            z = MEM["_action_z"](aa, x)
            if order:
                MEM["last_order_week"][i] = rnd - 1
            feats = list(x) + z
            contacted = bool(a.get("msg"))
            # Natural outcomes update only the baseline. Contacted outcomes
            # estimate incremental action effects with that baseline frozen.
            if not contacted:
                p = _sigmoid(_dot_both(list(x)))
                err = listen - p
                for k, v in x:
                    if v:
                        old = MEM["Wl"].get(k, 0.0)
                        MEM["Wl"][k] = old + lr * 0.55 * (err * v - 0.00004 * old)
                if was_expired:
                    p = _sigmoid(_dot_both_order(list(x)))
                    err = order - p
                    for k, v in x:
                        if v:
                            old = MEM["Wo"].get(k, 0.0)
                            MEM["Wo"][k] = old + lr * 0.55 * (err * v - 0.00004 * old)
                key = rec[5] if len(rec) > 5 else None
                if key is not None:
                    bl = MEM["base_l"].setdefault(key, [0.0, 0.0, 0.0])
                    bl[0] += 1.0
                    bl[1] += listen
                    if was_expired:
                        bo = MEM["base_o"].setdefault(key, [0.0, 0.0, 0.0])
                        bo[0] += 1.0
                        bo[1] += order
            else:
                p = _sigmoid(_dot_both(feats))
                err = listen - p
                for k, v in z:
                    if v:
                        old = MEM["Vl"].get(k, 0.0)
                        MEM["Vl"][k] = old + lr * (err * v - 0.00012 * old)
                if was_expired and not (a.get("trial")):
                    p = _sigmoid(_dot_both_order(feats))
                    err = order - p
                    for k, v in z:
                        if v:
                            old = MEM["Vo"].get(k, 0.0)
                            MEM["Vo"][k] = old + lr * (err * v - 0.00012 * old)
            if a.get("msg"):
                MEM["opt_n"] += 1.0
                if row is not None and int(row[9]):
                    MEM["opt_y"] += 1.0
            # Update observed RFM counters for future feature extraction.
            if row is not None or listen or order:
                if listen:
                    MEM["hlist"][i] += 1
                    MEM["hmr"][i] += 1 if a.get("msg") else 0
                if order:
                    MEM["hord"][i] += 1
                    if paid < 29:
                        MEM["hdisc"][i] += 1
                    if a.get("msg"):
                        MEM["hmo"][i] += 1
                if refund:
                    MEM["hrefund"][i] += 1
                if int(row[9]):
                    MEM["hopt"][i] += 1
    MEM["older_pending"] = pending
    # Use receipt only to validate/learn the actual trial charge.
    rec = obs.get("receipt") or {}
    try:
        tf = int(rec.get("trial_fen", 0))
        nt = sum(1 for row in events.values() if int(row[3]))
        if nt > 0 and tf > 0:
            per = tf / float(nt)
            if 50.0 <= per <= 500.0:
                MEM["trial_cost"] = 0.7 * MEM["trial_cost"] + 0.3 * per
    except Exception:
        pass


def _dot_both(feats):
    s = 0.0
    wl, vl = MEM["Wl"], MEM["Vl"]
    for k, v in feats:
        if v:
            s += (wl.get(k, 0.0) + vl.get(k, 0.0)) * v
    return max(-7.0, min(7.0, s))


def _dot_both_order(feats):
    s = 0.0
    wo, vo = MEM["Wo"], MEM["Vo"]
    for k, v in feats:
        if v:
            s += (wo.get(k, 0.0) + vo.get(k, 0.0)) * v
    return max(-7.0, min(7.0, s))


def _prob(feats, order=False):
    z = _dot_both_order(feats) if order else _dot_both(feats)
    return _sigmoid(z)


def _baseline_prob(key, model_p, order=False):
    table = MEM["base_o"] if order else MEM["base_l"]
    st = table.get(key)
    if not st or st[0] < 5:
        return model_p
    n, y = st[0], st[1]
    strength = 18.0 if order else 30.0
    return (y + strength * model_p) / (n + strength)


def _solve3(a, b):
    m = [list(a[i]) + [b[i]] for i in range(3)]
    for col in range(3):
        piv = max(range(col, 3), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-8:
            continue
        m[col], m[piv] = m[piv], m[col]
        q = m[col][col]
        for j in range(col, 4):
            m[col][j] /= q
        for r in range(3):
            if r == col:
                continue
            q = m[r][col]
            if q:
                for j in range(col, 4):
                    m[r][j] -= q * m[col][j]
    return [m[i][3] for i in range(3)]


def _future_fit(st, ridge, prior=None):
    if not st or st[0] <= 0:
        return list(prior or (0.0, 0.0, 0.0))
    n, sl, so, slo, sf, slf, sof = st
    a = [[n, sl, so], [sl, sl, slo], [so, slo, so]]
    b = [sf, slf, sof]
    for j in range(3):
        a[j][j] += ridge[j]
        if prior is not None:
            b[j] += ridge[j] * prior[j]
    try:
        return _solve3(a, b)
    except Exception:
        return list(prior or (0.0, 0.0, 0.0))


def _future_values(mb, horizon):
    h = max(1, min(11, int(horizon)))
    ck = (mb, h)
    if ck in MEM.get("fcache", {}):
        return MEM["fcache"][ck]
    g = MEM["future"].get((-1, h))
    if g is None:
        # Older histories may not support the longest horizon; nearest shorter
        # curve is a safe fallback.
        for hh in range(h - 1, 0, -1):
            g = MEM["future"].get((-1, hh))
            if g is not None:
                break
    glob = _future_fit(g, (8.0, 80.0, 120.0), (0.0, 80.0, -600.0))
    st = MEM["future"].get((mb, h), g)
    coef = _future_fit(st, (12.0, 160.0, 160.0), glob)
    # Conditional future associations are partly selection rather than causal.
    beta_l = max(-300.0, min(900.0, 0.55 * coef[1]))
    beta_o = max(-1200.0, min(1800.0, 0.65 * coef[2]))
    ans = (beta_l, beta_o)
    MEM.setdefault("fcache", {})[ck] = ans
    return ans


def _decide(obs):
    rnd = int(obs.get("round", 1))
    if rnd == 1 or not MEM or "_features" not in MEM:
        _reset(obs)
    else:
        _learn_previous(obs)
    MEM["round"] = rnd

    latest = [int(x) for x in obs.get("latest", [1, 1])]
    updates = obs.get("updates", [False, False])
    rivals = obs.get("rival_releases", [False, False])
    features_fn = MEM["_features"]
    action_z = MEM["_action_z"]
    pending_records = []
    batches = {}
    sent_ids = set()
    dt = MEM["delay"]["trial"]
    dc = MEM["delay"]["control"]
    if dt[0] >= 20:
        pt = (dt[1] + 2.0) / (dt[0] + 12.0)
        pc = (dc[1] + 2.0) / (dc[0] + 12.0)
        trial_delay_bonus = max(-300.0, min(900.0, 1800.0 * (pt - pc)))
    else:
        trial_delay_bonus = 60.0

    # Candidate discount grid; local refinement later around the best value.
    dgrid = (0, 3, 6, 9, 12, 15, 18, 22, 26, 28)
    hist_n = MEM.get("history_count", 0)
    if hist_n < 2000:
        control_rate = 0.010
        explore_rate = 0.002 if rnd == 1 else 0.0
        base_threshold = 120.0
    else:
        control_rate = 0.040 if rnd <= 2 else 0.030
        explore_rate = 0.035 if rnd == 1 else (0.025 if rnd <= 3 else 0.012)
        base_threshold = 35.0

    for row in obs.get("listeners", []):
        i, work, lastw, prog, until, auth, contact = [int(x) for x in row[:7]]
        if i < 1 or i > ID_MAX:
            continue
        # The opening row is authoritative for current state, including
        # memberships acquired before the reconstructed history.
        MEM["work"][i] = work
        MEM["last"][i] = lastw if lastw >= -50 else -99
        MEM["prog"][i] = max(0, prog)
        MEM["until"][i] = until
        if not auth or not contact:
            continue
        # Skip obviously inconsistent rows defensively.
        if lastw > rnd - 2:
            continue
        x, mb, rb = features_fn(i, rnd, latest, bool(updates[work]), bool(rivals[work]))
        if until < -50:
            x = [(k, 1.0 if k == "m6" else (0.0 if k == "m7" else v)) for k, v in x]
        if until < -50:
            mb = 6
        vals = dict(x)
        active = until >= rnd and until > -50
        was_expired = not active
        key = (work, rb, mb)

        base_feats = x
        pL0_model = _prob(base_feats, False)
        pL0 = _baseline_prob(key, pL0_model, False)
        if active:
            pO0 = 0.0
        else:
            pO0_model = _prob(base_feats, True)
            pO0 = _baseline_prob(key, pO0_model, True)
        f_ln, f_ol = _future_values(mb, 12 - rnd)
        opt_rate = (MEM["opt_y"] + 0.5) / (MEM["opt_n"] + 10.0)
        opt_risk = min(0.08, opt_rate * (1.0 + 0.22 * MEM["campmsg"][i] + 0.08 * MEM["hmsg"][i]))
        opt_cost = 70.0 + 35.0 * min(3.0, MEM["hord"][i])

        def value_for(a):
            z = action_z(a, vals)
            feats = x + z
            pL = _sigmoid(_logit(pL0) + _dot_z(z, False))
            if active or a.get("trial"):
                pO = 0.0
            else:
                if not z:
                    pO = pO0
                else:
                    delta_o = _dot_z(z, True)
                    pO = _sigmoid(_logit(pO0) + delta_o)
            d = int(a.get("d", 0))
            margin = (29 - d) * 96.0
            inc_order = pO * margin - pO0 * 29.0 * 96.0
            dl = pL - pL0
            do = pO - pO0
            val = inc_order - 45.0 * dl
            val += dl * f_ln + do * f_ol
            if a.get("msg"):
                val -= 38.0 + opt_risk * opt_cost
                if a.get("trial") and not active:
                    val -= MEM["trial_cost"]
                    val += trial_delay_bonus
            return val, pL, pO

        best_a = None
        best_v = 0.0  # no-contact is the zero incremental benchmark
        # Evaluate themes and offers.
        if active:
            offer_specs = [(False, 0)]
        else:
            offer_specs = [(False, d) for d in dgrid]
            offer_specs += [(True, 0)]
        for release in (False, True):
            for trial, d in offer_specs:
                if trial and d:
                    continue
                a = {"msg": True, "release": release, "trial": trial, "d": d}
                v, _, _ = value_for(a)
                # Uncertainty penalty for very thin historical cells.
                st = MEM["base_l"].get(key)
                if st is None or st[0] < 20:
                    v -= 12.0
                if v > best_v + 1e-9:
                    best_v, best_a = v, a

        # Randomized holdout and exploration. The holdout is essential for
        # causal uplift and baseline calibration in later weeks.
        u = MEM["rng"].random()
        chosen = None
        record_kind = "exploit"
        prior_contacts = MEM["campmsg"][i]
        if u < control_rate:
            chosen = None
            record_kind = "control"
        elif u < control_rate + explore_rate:
            record_kind = "explore"
            eu = MEM["rng"].random()
            release = bool(MEM["rng"].getrandbits(1))
            if active:
                chosen = {"msg": True, "release": release, "trial": False, "d": 0}
            elif eu < 0.24:
                chosen = {"msg": True, "release": release, "trial": False,
                          "d": MEM["rng"].choice((0, 0, 4, 8, 12))}
            elif eu < 0.94:
                chosen = {"msg": True, "release": release, "trial": False,
                          "d": MEM["rng"].choice((5, 8, 11, 14, 17, 20))}
            elif hist_n >= 2000:
                chosen = {"msg": True, "release": release, "trial": True, "d": 0}
            else:
                chosen = {"msg": True, "release": release, "trial": False, "d": 8}
        else:
            threshold = base_threshold + 22.0 * prior_contacts * prior_contacts
            if best_a is not None and best_v > threshold:
                chosen = best_a

        if chosen is not None:
            k = (1 if chosen.get("release") else 0,
                 1 if chosen.get("trial") else 0,
                 int(chosen.get("d", 0)))
            batches.setdefault(k, []).append(i)
            sent_ids.add(i)
            MEM["campmsg"][i] += 1
            MEM["last_sent"][i] = rnd
        if True:
            pending_records.append((i, tuple(x), was_expired,
                                    chosen if chosen is not None else {"msg": False},
                                    record_kind, key))

    action_batches = []
    for (release, trial, d), ids in sorted(batches.items()):
        # Defensive dedup; IDs were unique in listeners.
        ids = list(dict.fromkeys(ids))
        if not ids:
            continue
        b = {"ids": ids, "message": "release" if release else "continue",
              "trial": bool(trial), "discount_yuan": int(d)}
        action_batches.append(b)
    MEM["pending"] = {"round": rnd, "records": pending_records}
    return {"batches": action_batches}


def _dot_z(z, order=False):
    w = MEM["Wo"] if order else MEM["Wl"]
    v = MEM["Vo"] if order else MEM["Vl"]
    s = 0.0
    for k, val in z:
        if val:
            s += (w.get(k, 0.0) + v.get(k, 0.0)) * val
    return max(-6.0, min(6.0, s))


def decide(observation):
    try:
        return _decide(observation)
    except Exception as exc:
        # A valid empty action is preferable to an invalid/malformed delivery.
        MEM["last_error"] = repr(exc)
        return {"batches": []}


if __name__ == "__main__":
    # Minimal smoke test with 10,000 listeners and sparse history.
    N = 10000
    listeners = []
    history = []
    for i in range(1, N + 1):
        w = i % 2
        last = -15 + (i % 14)
        until = -99 if i % 3 == 0 else (i % 7)
        listeners.append([i, w, last, 1 + i % 20, until, 1, 1 if last <= -1 else 0])
        if i % 5 == 0:
            history.append([i, -8, 3, i % 3, 29 if i % 7 == 0 else 0, 0, 0])
    obs = {"round": 1, "rounds": 8, "updates": [True, False],
           "rival_releases": [False, True], "latest": [12, 9],
           "listeners": listeners,
           "past_calendar": [[w, max(1, 12 + w // 2), max(1, 9 + w // 3), 0, 0] for w in WEEKS],
           "history": history, "events": [], "receipt": {}}
    import time
    t = time.time()
    a = decide(obs)
    print("round1", time.time() - t, len(a.get("batches", [])), sum(len(b["ids"]) for b in a["batches"]), MEM.get("last_error"))
