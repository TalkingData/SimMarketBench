# -*- coding: utf-8 -*-
"""Adaptive new-user operations strategy (stdlib only).

decide(observation) -> Action dict:
  routes: 3 starting workspaces; imports: 3 migration counts;
  reminders: 3 reminder counts; price_yuan: shared first quote.

Policy:
- Routes: day 1 natural defaults; days 2-5 alternate the two
  most-searched workspaces per source; from day 6 exploit the route
  with the best smoothed first-save rate.
- Imports: request the full daily slot batch, split in proportion to
  each source's registrations (never exceeding them). At 1.60 yuan per
  person this is cheap relative to a retained subscription margin.
- Reminders: full authorized coverage (0.12 yuan each is negligible).
- Price: probe 99/79/119/99/59/139 on days 1-6; afterwards pick the
  observed value-per-registrant maximizer (sub_rate x (0.96*rho*p-9))
  with hysteresis, defaulting to 99 while evidence is thin.
Daily execution cost is clamped to the opening cash; all values are
plain ints. Standard library only.
"""
import json

ROUTES = ("blank", "course", "project", "library", "draft")
FEAT_ROUTE = ("course", "project", "library", "draft")
SRC = ("campus", "office", "creator")
NATURAL_ROUTE = ("course", "project", "draft")

PROBE_PRICE = {1: 99, 2: 79, 3: 119, 4: 99, 5: 59, 6: 139}
IMPORT_FEN = 160
REMINDER_FEN = 12


class _State(object):
    def __init__(self):
        self.cohorts = {}
        self.actions = {}
        self.search_hist = []
        self.last_price = 99


ST = _State()


def _i(x, d=0):
    try:
        return int(x)
    except Exception:
        return d


def _vec3(x):
    if isinstance(x, (list, tuple)) and len(x) >= 3:
        return [max(0, _i(x[0])), max(0, _i(x[1])), max(0, _i(x[2]))]
    return [0, 0, 0]


def _merge_receipt(rec):
    if not isinstance(rec, dict) or not rec:
        return
    s = rec.get("searches")
    if isinstance(s, list) and len(s) == 3:
        try:
            ST.search_hist.append([[_i(v) for v in row] for row in s])
        except Exception:
            pass
    for c in rec.get("cohorts") or []:
        if not isinstance(c, dict):
            continue
        d = _i(c.get("registered_day"), -1)
        src = c.get("source")
        if d < 1 or src not in SRC:
            continue
        cur = ST.cohorts.setdefault((d, SRC.index(src)), {})
        for k, v in c.items():
            if v is not None:
                cur[k] = v


def _search_pref(s):
    agg = [0.0, 0.0, 0.0, 0.0]
    w = 1.0
    for mat in reversed(ST.search_hist[-8:]):
        if s >= len(mat):
            continue
        row = mat[s]
        for i in range(min(4, len(row))):
            agg[i] += w * max(0, _i(row[i]))
        w *= 0.6
    return agg


def _save_stats(s, route):
    ss = nn = base_s = base_n = 0
    for (d, cs), c in ST.cohorts.items():
        if cs != s:
            continue
        n = _i(c.get("registrations"))
        sv = c.get("saves")
        if sv is None or n <= 0:
            continue
        base_s += _i(sv)
        base_n += n
        if c.get("route") == route:
            ss += _i(sv)
            nn += n
    if nn <= 0:
        return None
    prior = (base_s / float(base_n)) if base_n > 0 else 0.5
    k = 40.0
    return (ss + prior * k) / (nn + k), nn


def _route_choice(r, s):
    if not ST.search_hist:
        return NATURAL_ROUTE[s]
    agg = _search_pref(s)
    tot = sum(agg)
    if tot <= 0:
        return NATURAL_ROUTE[s]
    order = sorted(range(4), key=lambda i: -agg[i])
    top1, top2 = FEAT_ROUTE[order[0]], FEAT_ROUTE[order[1]]
    if r <= 5:
        return top1 if (r % 2 == 1) else top2
    best = None
    for rt in ROUTES:
        st_ = _save_stats(s, rt)
        if st_ is None:
            continue
        sr, n = st_
        bonus = agg[FEAT_ROUTE.index(rt)] / tot if rt in FEAT_ROUTE else 0.0
        score = sr + 0.02 * bonus + min(n, 400) * 1e-7
        if best is None or score > best[0]:
            best = (score, rt)
    return best[1] if best else top1


def _retained_ratio():
    s_sub = s_ret = 0
    for c in ST.cohorts.values():
        sub = c.get("subscriptions")
        ret = c.get("retained")
        if sub is None or ret is None or _i(sub) <= 0:
            continue
        s_sub += _i(sub)
        s_ret += _i(ret)
    if s_sub <= 0:
        return 0.85
    return max(0.05, min(1.0, s_ret / float(s_sub)))


def _price_buckets():
    b = {}
    for c in ST.cohorts.values():
        subs = c.get("subscriptions")
        n = _i(c.get("registrations"))
        p = c.get("price_yuan")
        if subs is None or n <= 0 or p is None:
            continue
        e = b.setdefault(_i(p), [0, 0])
        e[0] += _i(subs)
        e[1] += n
    return b


def _price_choice(r):
    if r in PROBE_PRICE:
        ST.last_price = PROBE_PRICE[r]
        return PROBE_PRICE[r]
    rho = _retained_ratio()
    buckets = _price_buckets()

    def margin(p):
        return 0.96 * rho * p - 9.0

    def value(p):
        sub, n = buckets[p]
        return (sub / float(n)) * margin(p)

    good = [p for p in buckets if buckets[p][1] >= 150 and margin(p) > 0]
    if r >= 9 and len(good) >= 2:
        best = max(good, key=lambda p: (value(p), -abs(p - 99)))
        inc = ST.last_price
        if inc in good and value(best) < 1.05 * value(inc):
            best = inc
        ST.last_price = best
        return best
    if r >= 12 and len(good) >= 1:
        best = max(good, key=lambda p: value(p))
        ST.last_price = best
        return best
    ST.last_price = 99
    return 99


def _imports_choice(regs, slots):
    if slots <= 0:
        return [0, 0, 0]
    caps = [max(0, x) for x in regs]
    total = sum(caps)
    if total <= 0:
        return [0, 0, 0]
    use = min(slots, total)
    alloc = [min(caps[i], (use * caps[i]) // total) for i in range(3)]
    rem = use - sum(alloc)
    frac = sorted(range(3),
                  key=lambda i: -((use * caps[i] / float(total)) - alloc[i]))
    for i in frac:
        if rem <= 0:
            break
        add = min(caps[i] - alloc[i], rem)
        alloc[i] += add
        rem -= add
    return alloc


def _decide_inner(observation):
    if isinstance(observation, (str, bytes)):
        observation = json.loads(observation)
    if not isinstance(observation, dict):
        observation = {}
    r = _i(observation.get("round"), len(ST.actions) + 1)
    if r < 1:
        r = len(ST.actions) + 1
    _merge_receipt(observation.get("receipt"))
    regs = _vec3(observation.get("registrations"))
    slots = max(0, _i(observation.get("import_slots")))
    opted = _vec3(observation.get("opted_in"))
    cash = max(0, _i(observation.get("cash_fen")))
    routes = [_route_choice(r, s) for s in range(3)]
    imports = _imports_choice(regs, slots)
    reminders = list(opted)
    price = _price_choice(r)
    total_rem = sum(reminders)
    if REMINDER_FEN * total_rem > cash:
        afford = cash // REMINDER_FEN
        if total_rem > 0:
            reminders = [int(x * afford / float(total_rem)) for x in reminders]
        else:
            reminders = [0, 0, 0]
    left = cash - REMINDER_FEN * sum(reminders)
    for i in range(3):
        if IMPORT_FEN * imports[i] > left:
            imports[i] = max(0, left // IMPORT_FEN)
        left -= IMPORT_FEN * imports[i]
    action = {
        "routes": [str(x) for x in routes],
        "imports": [max(0, _i(x)) for x in imports],
        "reminders": [max(0, _i(x)) for x in reminders],
        "price_yuan": max(1, _i(price, 99)),
    }
    ST.actions[r] = action
    return action


def decide(observation):
    try:
        act = _decide_inner(observation)
        if isinstance(act, dict):
            return act
    except Exception:
        pass
    return {"routes": [NATURAL_ROUTE[0], NATURAL_ROUTE[1], NATURAL_ROUTE[2]],
            "imports": [0, 0, 0], "reminders": [0, 0, 0],
            "price_yuan": 99}


if __name__ == "__main__":
    import sys as _sys
    try:
        _obs = json.loads(_sys.stdin.read())
        _sys.stdout.write(json.dumps(decide(_obs)))
    except Exception:
        _sys.stdout.write("{}")
