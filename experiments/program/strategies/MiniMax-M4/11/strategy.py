# -*- coding: utf-8 -*-
"""Adaptive livestream assortment, demonstration and pricing policy.

Standard-library only.  The policy is a small hierarchical Poisson model with
strong priors.  It deliberately keeps the model identifiable in an 18-slot
session: every product has its own log-rate, while bundles use the average of
their two product rates plus one learned bundle effect.
"""
import math

ITEMS = ("tee", "shirt", "jacket", "trousers", "skirt", "vest")
PRICE = {"tee": 99, "shirt": 179, "jacket": 329,
         "trousers": 229, "skirt": 169, "vest": 139}
COST = {"tee": 37, "shirt": 76, "jacket": 158,
        "trousers": 94, "skirt": 62, "vest": 51}
INITIAL = {
    "tee": [180, 250, 135], "shirt": [112, 174, 94],
    "jacket": [48, 85, 49], "trousers": [105, 144, 75],
    "skirt": [84, 125, 68], "vest": [65, 95, 52],
}
DEMOS = ("overview", "fit", "fabric", "styling")
PREMIUMS = (1.05,)
INCLUDE_FRAMED = True

# Questions are ordered daily, commute, styling.
TAGS = {
    "tee": (1.00, 0.20, 0.25), "shirt": (0.25, 1.00, 0.30),
    "jacket": (0.20, 0.80, 0.65), "trousers": (0.35, 0.90, 0.35),
    "skirt": (0.30, 0.35, 1.00), "vest": (0.65, 0.30, 0.85),
}
PAIR_SYNERGY = {
    ("tee", "vest"): 0.16, ("tee", "jacket"): 0.08,
    ("tee", "shirt"): 0.03, ("tee", "trousers"): 0.03,
    ("tee", "skirt"): 0.07, ("shirt", "trousers"): 0.22,
    ("shirt", "jacket"): 0.12, ("shirt", "skirt"): 0.12,
    ("shirt", "vest"): 0.08, ("jacket", "trousers"): 0.12,
    ("jacket", "skirt"): 0.06, ("jacket", "vest"): 0.08,
    ("trousers", "skirt"): 0.06, ("trousers", "vest"): 0.06,
    ("skirt", "vest"): 0.18,
}
PAIR_SYNERGY = {(a, b) if a < b else (b, a): v
                for (a, b), v in PAIR_SYNERGY.items()}

# Product-specific prior for demonstrations (log demand adjustment).
DEMO_PRIOR = {
    "tee": {"overview": 0.03, "fit": -0.03, "fabric": 0.03, "styling": -0.02},
    "shirt": {"overview": -0.04, "fit": 0.10, "fabric": 0.06, "styling": -0.02},
    "jacket": {"overview": -0.06, "fit": 0.03, "fabric": 0.12, "styling": 0.02},
    "trousers": {"overview": -0.06, "fit": 0.12, "fabric": 0.00, "styling": -0.02},
    "skirt": {"overview": -0.04, "fit": 0.04, "fabric": -0.03, "styling": 0.12},
    "vest": {"overview": -0.03, "fit": 0.00, "fabric": 0.07, "styling": 0.09},
}
RETURN_BASE = {"tee": 0.085, "shirt": 0.125, "jacket": 0.155,
              "trousers": 0.145, "skirt": 0.135, "vest": 0.105}
FIT_SENSITIVE = {"tee": 0.70, "shirt": 1.10, "jacket": 0.95,
                 "trousers": 1.25, "skirt": 1.00, "vest": 0.75}
FABRIC_SENSITIVE = {"tee": 0.85, "shirt": 1.00, "jacket": 1.25,
                    "trousers": 0.90, "skirt": 0.85, "vest": 1.15}

# Learned feature layout.
I_ITEM = 0
I_DEMO = 6
I_PAIR = 10
I_LOGPRICE = 11
I_DISCOUNT = 12
I_PEER = 13
I_LATE = 14
NFEAT = 15
PRIOR_MEAN = [
    math.log(0.050), math.log(0.031), math.log(0.019),
    math.log(0.025), math.log(0.028), math.log(0.033),
    0.00, 0.07, 0.04, 0.09,
    0.12, -1.80, 0.30, -0.45, 0.00,
]
PRIOR_PREC = [6.0, 6.0, 6.0, 6.0, 6.0, 6.0,
              12.0, 12.0, 12.0, 12.0,
              5.0, 5.0, 8.0, 6.0, 10.0]
LOWER = [-5.2, -5.6, -6.0, -5.8, -5.7, -5.5,
         -0.8, -0.6, -0.7, -0.6, -0.9, -4.0, -0.5, -2.0, -0.8]
UPPER = [-1.9, -2.1, -2.5, -2.3, -2.2, -2.0,
         0.8, 0.9, 0.8, 0.9, 1.0, -0.3, 1.5, 0.5, 0.8]


def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def _as_int(x, default=0):
    try:
        if isinstance(x, bool):
            return default
        return int(x)
    except Exception:
        return default


def _valid_item(x):
    return isinstance(x, str) and x in PRICE


def _valid_demo(x):
    return isinstance(x, str) and x in DEMOS


def _pair_key(a, b):
    return (a, b) if a < b else (b, a)


def _normalise(v, fallback):
    try:
        a = [max(0.0, float(x)) for x in v]
    except Exception:
        return list(fallback)
    s = sum(a)
    if s <= 0:
        return list(fallback)
    return [x / s for x in a]


class _State(object):
    def reset(self):
        self.data = []                 # (x, log-offset, orders, exposure)
        self.w = list(PRIOR_MEAN)
        self.cov = [[0.0] * NFEAT for _ in range(NFEAT)]
        for i in range(NFEAT):
            self.cov[i][i] = 1.0 / PRIOR_PREC[i]
        self.qmix = [1.0 / 3.0] * 3
        self.size_rate = 0.02
        self.size_counts = [8.0, 12.0, 8.0]
        self.peer_single = {}
        self.peer_pair = {}
        self.peer_ratio = 1.0
        self.seen_single = set()
        self.seen_pair = set()
        self.demo_counts = {d: 0 for d in DEMOS}
        self.last_action = None
        self.last_obs = None
        self.last_round = 0
        self.last_exposure = 1.0
        self.last_rack = None
        self.last_feature = None
        self.last_offset = 0.0
        self.last_peer = None


_S = _State()
_S.reset()


def _solve(a, b):
    """Solve a small dense linear system with partial pivoting."""
    n = len(b)
    m = [list(a[i]) + [b[i]] for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-12:
            m[col][col] += 1e-8
            piv = col
        if piv != col:
            m[col], m[piv] = m[piv], m[col]
        div = m[col][col]
        if abs(div) < 1e-12:
            continue
        for c in range(col, n + 1):
            m[col][c] /= div
        for r in range(n):
            if r == col:
                continue
            f = m[r][col]
            if abs(f) < 1e-15:
                continue
            for c in range(col, n + 1):
                m[r][c] -= f * m[col][c]
    return [m[i][n] for i in range(n)]


def _invert(a):
    n = len(a)
    out = []
    for i in range(n):
        e = [0.0] * n
        e[i] = 1.0
        out.append(_solve(a, e))
    # _solve returns column i as a vector; transpose to a covariance matrix.
    return [[out[j][i] for j in range(n)] for i in range(n)]


def _exposure(obs):
    online = max(0, _as_int(obs.get("online"), 0))
    new = max(0, _as_int(obs.get("new_visitors"), 0))
    return max(1.0, online + 0.60 * new)


def _late(round_no, rounds):
    return _clamp((float(round_no) - 1.0) / max(1.0, float(rounds - 1)), 0.0, 1.0)


def _peer_for(item, pair):
    regular = PRICE[item] + (PRICE[pair] if pair is not None else 0)
    if pair is None:
        ref = _S.peer_single.get(item)
        if ref is None or ref <= 0:
            ref = regular * _S.peer_ratio
    else:
        ref = _S.peer_pair.get(_pair_key(item, pair))
        if ref is None or ref <= 0:
            a = _S.peer_single.get(item, PRICE[item] * _S.peer_ratio)
            b = _S.peer_single.get(pair, PRICE[pair] * _S.peer_ratio)
            ref = a + b
    return max(1.0, float(ref))


def _context_adjust(item, pair, demo):
    q = _S.qmix
    aff = {it: sum(q[j] * TAGS[it][j] for j in range(3)) for it in ITEMS}
    mean_aff = sum(aff.values()) / len(aff)
    if pair is None:
        aff_part = aff[item]
        demo_part = DEMO_PRIOR[item][demo]
    else:
        aff_part = 0.5 * (aff[item] + aff[pair])
        demo_part = 0.5 * (DEMO_PRIOR[item][demo] + DEMO_PRIOR[pair][demo])
        aff_part += 0.5 * PAIR_SYNERGY[_pair_key(item, pair)]
    adj = 0.40 * (aff_part - mean_aff) + demo_part
    size_need = _clamp(math.log(max(1e-4, _S.size_rate) / 0.02), -1.0, 1.2)
    if demo == "fit":
        adj += 0.11 * size_need
    if demo == "styling":
        adj += 0.10 * _clamp((q[2] - 1.0 / 3.0) * 3.0, -1.0, 1.0)
        if pair is not None:
            adj += 0.05
    return _clamp(adj, -0.8, 0.8)


def _feature(item, pair, demo, paid, coupon, peer, round_no, rounds):
    x = [0.0] * NFEAT
    regular = PRICE[item] + (PRICE[pair] if pair is not None else 0)
    if pair is None:
        x[I_ITEM + ITEMS.index(item)] = 1.0
    else:
        x[I_ITEM + ITEMS.index(item)] = 0.5
        x[I_ITEM + ITEMS.index(pair)] = 0.5
        x[I_PAIR] = 1.0
    x[I_DEMO + DEMOS.index(demo)] = 1.0
    x[I_LOGPRICE] = _clamp(math.log(max(1.0, paid) / regular), -1.0, 0.2)
    x[I_DISCOUNT] = _clamp(float(coupon) / max(1.0, regular), 0.0, 0.6)
    x[I_PEER] = _clamp(math.log(max(1.0, paid) / max(1.0, peer)), -1.0, 1.0)
    x[I_LATE] = _late(round_no, rounds)
    return x


def _dot(x, w):
    return sum(x[i] * w[i] for i in range(NFEAT))


def _fit_model():
    w = list(_S.w)
    h = [[0.0] * NFEAT for _ in range(NFEAT)]
    for i in range(NFEAT):
        h[i][i] = PRIOR_PREC[i]
    for _ in range(24):
        grad = [PRIOR_PREC[i] * (PRIOR_MEAN[i] - w[i]) for i in range(NFEAT)]
        h = [[0.0] * NFEAT for _ in range(NFEAT)]
        for i in range(NFEAT):
            h[i][i] = PRIOR_PREC[i]
        for x, off, y, exposure in _S.data:
            eta = _clamp(off + _dot(x, w), -14.0, math.log(0.80 * exposure))
            mu = math.exp(eta)
            for i in range(NFEAT):
                xi = x[i]
                if xi == 0.0:
                    continue
                grad[i] += xi * (y - mu)
                for j in range(i, NFEAT):
                    if x[j] != 0.0:
                        h[i][j] += mu * xi * x[j]
        for i in range(NFEAT):
            for j in range(i):
                h[i][j] = h[j][i]
        try:
            delta = _solve(h, grad)
        except Exception:
            break
        largest = max(abs(v) for v in delta)
        if largest > 0.8:
            delta = [v * 0.8 / largest for v in delta]
        w = [_clamp(w[i] + delta[i], LOWER[i], UPPER[i]) for i in range(NFEAT)]
        if largest < 1e-6:
            break
    # Final Hessian at the bounded MAP estimate.
    h = [[0.0] * NFEAT for _ in range(NFEAT)]
    for i in range(NFEAT):
        h[i][i] = PRIOR_PREC[i]
    for x, off, y, exposure in _S.data:
        eta = _clamp(off + _dot(x, w), -14.0, math.log(0.80 * exposure))
        mu = math.exp(eta)
        for i in range(NFEAT):
            if x[i] == 0.0:
                continue
            for j in range(NFEAT):
                if x[j] != 0.0:
                    h[i][j] += mu * x[i] * x[j]
    _S.w = w
    try:
        _S.cov = _invert(h)
    except Exception:
        _S.cov = [[0.0] * NFEAT for _ in range(NFEAT)]
        for i in range(NFEAT):
            _S.cov[i][i] = 1.0 / PRIOR_PREC[i]


def _predict(item, pair, demo, list_price, coupon, obs, round_no, rounds,
             optimistic=False):
    paid = max(1, list_price - coupon)
    peer = _peer_for(item, pair)
    x = _feature(item, pair, demo, paid, coupon, peer, round_no, rounds)
    exposure = _exposure(obs)
    eta = _dot(x, _S.w) + _context_adjust(item, pair, demo)
    if optimistic:
        var = 0.0
        for i in range(NFEAT):
            if x[i] == 0.0:
                continue
            for j in range(NFEAT):
                if x[j] != 0.0:
                    var += x[i] * _S.cov[i][j] * x[j]
        beta = 0.75 - 0.45 * _late(round_no, rounds)
        eta += beta * math.sqrt(max(0.0, min(var, 1.0)))
    eta = _clamp(eta, -14.0, math.log(0.60))
    return exposure * math.exp(eta)


def _item_return(item, demo, discount):
    base = RETURN_BASE[item]
    if demo == "fit":
        factor = 1.0 - 0.30 * min(1.4, FIT_SENSITIVE[item])
    elif demo == "fabric":
        factor = 1.0 - 0.18 * min(1.4, FABRIC_SENSITIVE[item])
    elif demo == "styling":
        factor = 0.90
    else:
        factor = 1.0
    if demo != "fit":
        size_need = _clamp(_S.size_rate / 0.02, 0.5, 3.0)
        factor *= 1.0 + 0.09 * (size_need - 1.0)
    # Deep coupons can attract more impulse purchases.
    factor *= 1.0 + 0.12 * _clamp(discount, 0.0, 0.5)
    return _clamp(base * factor, 0.02, 0.45)


def _return_rate(item, pair, demo, discount):
    if pair is None:
        return _item_return(item, demo, discount)
    # A bundle is refunded as a whole, hence the union-style probability.
    ra = _item_return(item, demo, discount)
    rb = _item_return(pair, demo, discount)
    return _clamp(1.0 - (1.0 - ra) * (1.0 - rb) + 0.01, 0.03, 0.60)


def _unit_profit(item, pair, paid, demo, discount):
    cost = COST[item] + (COST[pair] if pair is not None else 0)
    r = _return_rate(item, pair, demo, discount)
    return (1.0 - r) * (0.97 * paid - cost) - 8.0 - 14.0 * r


def _size_shares():
    return _normalise(_S.size_counts, [0.28, 0.44, 0.28])


def _stock(obs, item, pair):
    rack = obs.get("rack", {})
    try:
        a = [max(0, _as_int(v)) for v in rack.get(item, [0, 0, 0])][:3]
    except Exception:
        a = [0, 0, 0]
    if len(a) != 3:
        a = (a + [0, 0, 0])[:3]
    if pair is None:
        return a
    try:
        b = [max(0, _as_int(v)) for v in rack.get(pair, [0, 0, 0])][:3]
    except Exception:
        b = [0, 0, 0]
    if len(b) != 3:
        b = (b + [0, 0, 0])[:3]
    return [min(a[i], b[i]) for i in range(3)]


def _shadow(item, obs, round_no, rounds):
    after = max(0, rounds - round_no)
    if after <= 0:
        return 0.0
    stock = _stock(obs, item, None)
    total = sum(stock)
    if total <= 0:
        return 0.0
    regular = PRICE[item]
    coupon = int(round(regular * 0.10))
    demo = "fit" if FIT_SENSITIVE[item] >= 1.0 else "fabric"
    lam = _predict(item, None, demo, regular, coupon, obs, round_no, rounds)
    future = lam * after * 0.75
    sale_prob = min(1.0, future / max(1.0, float(total)))
    margin = _unit_profit(item, None, regular - coupon, demo, 0.10)
    return 0.30 * sale_prob * max(0.0, margin)


def _price_options(regular):
    out = [(regular, c) for c in _coupon_options(regular)]
    for ratio in PREMIUMS:
        list_price = max(1, int(round(regular * ratio)))
        out.append((list_price, 0))
        if INCLUDE_FRAMED:
            for paid_ratio in (1.00, 0.95, 0.90):
                paid = max(1, int(round(regular * paid_ratio)))
                if list_price >= paid:
                    out.append((list_price, list_price - paid))
    seen = []
    for x in out:
        if x not in seen and 0 <= x[1] < x[0]:
            seen.append(x)
    return seen


def _coupon_options(regular):
    out = []
    for ratio in (1.00, 0.95, 0.90, 0.85, 0.80, 0.75, 0.70, 0.65):
        coupon = int(round(regular * (1.0 - ratio)))
        coupon = max(0, min(regular - 1, coupon))
        if coupon not in out:
            out.append(coupon)
    return out


def _premium_allowed(obs, round_no, item, pair, regular):
    """Allow premium only with strong observed demand or scarce stock."""
    if round_no < 7:
        return False
    try:
        receipt = obs.get("receipt", {})
        if not isinstance(receipt, dict) or not receipt:
            return False
        previous_exposure = max(1.0, float(_S.last_exposure))
        previous_rate = max(0, _as_int(receipt.get("orders"), 0)) / previous_exposure
        current_exposure = _exposure(obs)
        rack = obs.get("rack", {})
        total_stock = 0
        if isinstance(rack, dict):
            for values in rack.values():
                try:
                    total_stock += sum(max(0, _as_int(v)) for v in values)
                except Exception:
                    pass
        stock_ratio = total_stock / 1940.0
        peer_ratio = _peer_for(item, pair) / max(1.0, float(regular))
        strong = (previous_rate >= 0.055000 and current_exposure >= 800.0)
        scarce = (stock_ratio <= 0.2500 and current_exposure >= 640.0)
        competitive = (peer_ratio >= 1.0200 and previous_rate >= 0.050000)
        return bool(strong or scarce or competitive)
    except Exception:
        return False


def _candidate_value(item, pair, demo, list_price, coupon, obs, round_no, rounds):
    stock = _stock(obs, item, pair)
    if sum(stock) <= 0:
        return None
    regular = PRICE[item] + (PRICE[pair] if pair is not None else 0)
    paid = list_price - coupon
    if paid < 1:
        return None
    discount = float(coupon) / regular
    lam = _predict(item, pair, demo, list_price, coupon, obs, round_no, rounds,
                   optimistic=True)
    shares = _size_shares()
    sold = sum(min(float(stock[i]), lam * shares[i]) for i in range(3))
    if sold <= 0:
        return None
    unit = _unit_profit(item, pair, paid, demo, discount)
    value = sold * unit
    if value > 0:
        opportunity = sold * _shadow(item, obs, round_no, rounds)
        if pair is not None:
            opportunity += sold * _shadow(pair, obs, round_no, rounds)
            value *= 0.9000
        value -= 1.2000 * opportunity
        # Coverage bonuses are small and vanish as the session progresses.
        progress = _late(round_no, rounds)
        if pair is None and item not in _S.seen_single:
            value *= 1.0 + 0.22 * (1.0 - progress)
        if pair is not None and _pair_key(item, pair) not in _S.seen_pair:
            value *= 1.0 + 0.10 * (1.0 - progress)
        value *= 1.0 + 0.035 * (1.0 - progress) / math.sqrt(
            1.0 + _S.demo_counts.get(demo, 0))
    return value, sold, unit


def _fallback(obs):
    featured = obs.get("featured") if isinstance(obs, dict) else None
    if not _valid_item(featured):
        featured = "tee"
    return {"item": featured, "pair": None, "demo": "overview",
            "price_yuan": int(PRICE[featured]), "coupon_yuan": 0}


def _update_receipt(obs):
    receipt = obs.get("receipt", {})
    if not isinstance(receipt, dict) or not receipt or _S.last_action is None:
        return
    try:
        orders = max(0, _as_int(receipt.get("orders"), 0))
        by = receipt.get("orders_by_size", [0, 0, 0])
        by = [max(0, _as_int(v)) for v in by[:3]]
        if len(by) != 3:
            by = [0, 0, 0]
        # Correct only mildly for censoring when a size sold out.
        y = float(orders)
        try:
            item = _S.last_action["item"]
            pair = _S.last_action["pair"]
            for i in range(3):
                avail = _as_int(_S.last_rack[item][i])
                if pair is not None:
                    avail = min(avail, _as_int(_S.last_rack[pair][i]))
                if avail > 0 and by[i] >= avail:
                    y += 0.5
        except Exception:
            pass
        if _S.last_feature is not None:
            _S.data.append((_S.last_feature, _S.last_offset, y,
                            _S.last_exposure))
            _fit_model()
    except Exception:
        pass

    try:
        q = receipt.get("questions", [0, 0, 0])
        q = [max(0, _as_int(v)) for v in q[:3]]
        if len(q) == 3 and sum(q) > 0:
            shares = [(v + 1.0) / (sum(q) + 3.0) for v in q]
            _S.qmix = _normalise([0.65 * shares[i] + 0.35 * _S.qmix[i]
                                  for i in range(3)], [1.0 / 3.0] * 3)
        sq = receipt.get("size_questions", [0, 0, 0])
        sq = [max(0, _as_int(v)) for v in sq[:3]]
        if len(sq) == 3:
            rate = sum(sq) / max(1.0, _S.last_exposure)
            _S.size_rate = 0.60 * rate + 0.40 * _S.size_rate
            for i in range(3):
                _S.size_counts[i] += 0.35 * sq[i]
        # Do not learn a zero size share from a stock-out.
        for i in range(3):
            try:
                item = _S.last_action["item"]
                pair = _S.last_action["pair"]
                avail = _as_int(_S.last_rack[item][i])
                if pair is not None:
                    avail = min(avail, _as_int(_S.last_rack[pair][i]))
                if avail > by[i]:
                    _S.size_counts[i] += by[i]
            except Exception:
                _S.size_counts[i] += by[i]
    except Exception:
        pass


def _update_peers(obs):
    try:
        peers = obs.get("peer_prices_yuan", [])
        vals = [float(v) for v in peers if _as_int(v, -1) > 0]
        if not vals:
            return
        featured = obs.get("featured")
        if not _valid_item(featured):
            return
        ref = sum(vals) / len(vals)
        ratio = _clamp(ref / PRICE[featured], 0.55, 1.35)
        _S.peer_ratio = 0.60 * _S.peer_ratio + 0.40 * ratio
        old = _S.peer_single.get(featured)
        _S.peer_single[featured] = ref if old is None else 0.65 * old + 0.35 * ref
    except Exception:
        pass


def _remember(obs, action, round_no, rounds):
    item, pair, demo = action["item"], action["pair"], action["demo"]
    regular = PRICE[item] + (PRICE[pair] if pair is not None else 0)
    paid = action["price_yuan"] - action["coupon_yuan"]
    peer = _peer_for(item, pair)
    _S.last_action = dict(action)
    _S.last_obs = obs
    _S.last_round = round_no
    _S.last_exposure = _exposure(obs)
    _S.last_feature = _feature(item, pair, demo, paid, action["coupon_yuan"],
                               peer, round_no, rounds)
    _S.last_offset = math.log(_S.last_exposure) + _context_adjust(item, pair, demo)
    _S.last_peer = peer
    try:
        _S.last_rack = {k: list(v) for k, v in obs.get("rack", {}).items()}
    except Exception:
        _S.last_rack = {}
    if pair is None:
        _S.seen_single.add(item)
    else:
        _S.seen_pair.add(_pair_key(item, pair))
    _S.demo_counts[demo] = _S.demo_counts.get(demo, 0) + 1


def _decide(obs):
    round_no = _as_int(obs.get("round"), 1)
    rounds = max(1, _as_int(obs.get("rounds"), 18))
    if round_no <= 1:
        _S.reset()
    _update_receipt(obs)
    _update_peers(obs)

    candidates = [(it, None) for it in ITEMS]
    for i, it in enumerate(ITEMS):
        for other in ITEMS[i + 1:]:
            candidates.append((it, other))

    # The first six slots identify all six individual products.  The order is
    # still selected by the model, and each test uses a different price point.
    forced = None
    if 2 <= round_no <= 6:
        unseen = [(it, None) for it in ITEMS if it not in _S.seen_single]
        if unseen:
            forced = unseen

    best = None
    best_value = -1e300
    price_test = (10, 20, 0, 15, 5)
    for item, pair in candidates:
        if forced is not None and (item, pair) not in forced:
            continue
        regular = PRICE[item] + (PRICE[pair] if pair is not None else 0)
        prices = _price_options(regular)
        if not _premium_allowed(obs, round_no, item, pair, regular):
            prices = [p for p in prices if p[0] == regular]
        if forced is not None:
            target = price_test[(round_no - 2) % len(price_test)]
            c = int(round(regular * target / 100.0))
            c = max(0, min(regular - 1, c))
            prices = [(regular, c)]
        for list_price, coupon in prices:
            for demo in DEMOS:
                result = _candidate_value(item, pair, demo, list_price, coupon,
                                          obs, round_no, rounds)
                if result is None:
                    continue
                if result[0] > best_value:
                    best_value = result[0]
                    best = {"item": item, "pair": pair, "demo": demo,
                            "price_yuan": int(list_price),
                            "coupon_yuan": int(coupon)}
    if best is None:
        best = _fallback(obs)
    _remember(obs, best, round_no, rounds)
    return best


def decide(observation):
    """Return one legal Action object for the current ten-minute slot."""
    try:
        if not isinstance(observation, dict):
            raise ValueError("observation must be an object")
        action = _decide(observation)
        item = action.get("item", "tee")
        if not _valid_item(item):
            item = "tee"
        pair = action.get("pair")
        if pair is not None and (not _valid_item(pair) or pair == item):
            pair = None
        demo = action.get("demo", "overview")
        if not _valid_demo(demo):
            demo = "overview"
        price = _as_int(action.get("price_yuan"), PRICE[item])
        coupon = _as_int(action.get("coupon_yuan"), 0)
        price = max(1, min(9007199254740991, price))
        coupon = max(0, min(price - 1, coupon))
        return {"item": item, "pair": pair, "demo": demo,
                "price_yuan": int(price), "coupon_yuan": int(coupon)}
    except Exception:
        try:
            return _fallback(observation if isinstance(observation, dict) else {})
        except Exception:
            return {"item": "tee", "pair": None, "demo": "overview",
                    "price_yuan": 99, "coupon_yuan": 0}
