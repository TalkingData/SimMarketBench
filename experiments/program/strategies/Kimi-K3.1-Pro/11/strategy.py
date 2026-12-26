"""Adaptive merchandise and pricing policy for the 18-round live stream.

Only the Python standard library is used.  The module deliberately keeps all
state in memory: every market is started in a fresh interpreter/process.
"""
import math

_ITEMS = ("tee", "shirt", "jacket", "trousers", "skirt", "vest")
_LIST = {"tee": 99, "shirt": 179, "jacket": 329,
         "trousers": 229, "skirt": 169, "vest": 139}
_COST = {"tee": 37, "shirt": 76, "jacket": 158,
         "trousers": 94, "skirt": 62, "vest": 51}
# Conversion priors at a normal live-stream discount.  They are deliberately
# conservative; observations, rather than these numbers, set the later scale.
_RATE = {"tee": .090, "shirt": .064, "jacket": .043,
         "trousers": .057, "skirt": .060, "vest": .070}
_RETURN = {"tee": .13, "shirt": .18, "jacket": .23,
           "trousers": .24, "skirt": .21, "vest": .16}
_DEMO = {"overview": 1.00, "fit": 1.055,
         "fabric": 1.035, "styling": .985}
_LAST_ROUND = 0
_PENDING = None
_HISTORY = []


def _clip(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def _capacity(item, pair, rack):
    """Number of orders physically possible, respecting each size."""
    try:
        a = rack.get(item, {})
        if pair is None:
            return max(0, sum(max(0, int(a.get(s, 0))) for s in ("S", "M", "L")))
        b = rack.get(pair, {})
        return max(0, sum(min(max(0, int(a.get(s, 0))),
                              max(0, int(b.get(s, 0))))
                          for s in ("S", "M", "L")))
    except (AttributeError, TypeError, ValueError):
        return 0


def _learn(receipt):
    """Calibrate demand with the single receipt revealed by the workbench."""
    global _PENDING
    if not _PENDING or not isinstance(receipt, dict) or not receipt:
        _PENDING = None
        return
    p = _PENDING
    try:
        orders = max(0, int(receipt.get("orders", 0)))
    except (TypeError, ValueError):
        orders = 0
    row = dict(p)
    row["orders"] = orders
    row["questions"] = receipt.get("questions", [0, 0, 0])
    row["stayed"] = receipt.get("stayed", 0)
    _HISTORY.append(row)
    _PENDING = None


def _calibration(item, demo):
    """Shrunk multiplicative corrections; avoid overfitting one noisy round."""
    if not _HISTORY:
        return 1.0, 1.0, 1.0
    total_o = sum(h["orders"] for h in _HISTORY)
    total_e = sum(h["raw"] for h in _HISTORY)
    glob = _clip((total_o + 18.0) / (total_e + 18.0), .25, 3.2)
    hs = [h for h in _HISTORY if h["item"] == item or h.get("pair") == item]
    io = sum(h["orders"] for h in hs)
    ie = sum(h["raw"] for h in hs)
    # A secondary item in a bundle is weaker evidence than a featured item.
    strength = 6.0 if hs else 11.0
    local = _clip((io + strength) / (ie + strength), .38, 2.5)
    ds = [h for h in _HISTORY if h["demo"] == demo]
    do = sum(h["orders"] for h in ds)
    de = sum(h["raw"] for h in ds)
    dm = _clip((do + 10.0) / (de + 10.0), .65, 1.5)
    return glob ** .72, local ** .68, dm ** .22


def _taste(item):
    """Use service questions as a weak, not dominant, assortment signal."""
    if not _HISTORY:
        return 1.0
    q = _HISTORY[-1].get("questions", [0, 0, 0])
    try:
        daily, commute, outfit = [max(0.0, float(x)) for x in q[:3]]
    except (TypeError, ValueError, IndexError):
        return 1.0
    z = daily + commute + outfit
    if z < 3.0:
        return 1.0
    daily, commute, outfit = daily / z, commute / z, outfit / z
    if item in ("tee", "vest"):
        affinity = .55 * daily + .15 * commute + .30 * outfit
    elif item in ("shirt", "trousers"):
        affinity = .18 * daily + .62 * commute + .20 * outfit
    elif item == "jacket":
        affinity = .12 * daily + .56 * commute + .32 * outfit
    else:  # skirt
        affinity = .20 * daily + .35 * commute + .45 * outfit
    return _clip(.88 + .36 * affinity, .91, 1.10)


def _demo_return(item, demo, paired):
    r = _RETURN[item]
    if paired:
        # A bundle is returned as one order and has somewhat more after-sale risk.
        r = min(.34, r + .025)
    if demo == "fit":
        r *= .80
    elif demo == "fabric":
        r *= .91
    elif demo == "styling":
        r *= .90 if paired else .96
    return r


def _unit_profit(net, cost, item, demo, paired):
    r = _demo_return(item, demo, paired)
    # Platform commission is on retained receipts only.  Every shipped order
    # pays freight, and every returned order additionally pays processing.
    return (1.0 - r) * (.97 * net - cost) - 8.0 - 14.0 * r


def _peer_reference(obs, regular):
    try:
        pp = [float(x) for x in obs.get("peer_prices_yuan", [])
              if isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0]
    except (TypeError, ValueError):
        pp = []
    if not pp:
        return .90 * regular, 1.10 * regular
    pp.sort()
    med = pp[len(pp) // 2] if len(pp) % 2 else .5 * (pp[len(pp)//2-1] + pp[len(pp)//2])
    # Peer quotes can concern different assortments.  Clip their influence so
    # an unrelated cheap quote cannot trigger a loss-making price war.
    comparable = _clip(med, .58 * regular, 1.12 * regular)
    return .78 * (.90 * regular) + .22 * comparable, comparable


def _candidate(obs, item, pair, demo, net, rack, round_no):
    regular = _LIST[item] + (_LIST[pair] if pair else 0)
    cost = _COST[item] + (_COST[pair] if pair else 0)
    cap = _capacity(item, pair, rack)
    if cap <= 0:
        return None
    online = max(0.0, float(obs.get("online", 0) or 0))
    new = max(0.0, float(obs.get("new_visitors", 0) or 0))
    # Most exposure comes from people currently online; a small new-visitor
    # increment captures traffic arriving during this ten-minute segment.
    exposure = max(1.0, online + .12 * new)
    glob, local, dm = _calibration(item, demo)
    base = _RATE[item]
    paired = pair is not None
    if paired:
        # Bundle conversion is lower, but its basket contribution is larger.
        second = _clip(_RATE[pair] / .065, .65, 1.35)
        base *= .60 * (.82 + .18 * second)
    demo_mult = _DEMO[demo]
    if demo == "fit" and item in ("trousers", "skirt", "shirt"):
        demo_mult *= 1.055
    if demo == "fabric" and item in ("tee", "jacket", "vest"):
        demo_mult *= 1.045
    if paired and demo == "styling":
        demo_mult *= 1.17
    if paired and demo == "fit":
        demo_mult *= .98
    fair, peer = _peer_reference(obs, regular)
    # Smooth reference-price response.  It permits margin/price tradeoffs but
    # bounds extreme predictions when traffic is tiny or noisy.
    price_mult = _clip(math.exp(-2.65 * (net / max(1.0, fair) - 1.0)), .16, 2.25)
    if peer > 0:
        price_mult *= _clip(math.exp(-.48 * max(0.0, net / peer - 1.08)), .55, 1.0)
    # Repeating an identical rack fatigues the audience; rotation gets a mild
    # novelty benefit.  This also prevents one cheap basic item monopolizing.
    fatigue = 1.0
    if _HISTORY:
        last = _HISTORY[-1]
        if last["item"] == item and last.get("pair") == pair:
            fatigue *= .78
        elif last["item"] == item:
            fatigue *= .90
        uses = sum(1 for h in _HISTORY[-4:] if h["item"] == item or h.get("pair") == item)
        fatigue *= 1.0 - .055 * uses
    else:
        fatigue = 1.0
    novelty = 1.075 if not any(h["item"] == item or h.get("pair") == item for h in _HISTORY) else 1.0
    taste = .5 * (_taste(item) + (_taste(pair) if pair else _taste(item)))
    raw = exposure * base * glob * local * dm * demo_mult * price_mult * fatigue * novelty * taste
    raw = max(0.0, raw)
    expected = min(float(cap), raw)
    profit = _unit_profit(net, cost, item, demo, paired)
    # If the predicted contribution is negative, no discount can make the rack
    # attractive; still return a finite score so a valid action is available.
    score = expected * profit
    # Tiny exploration premium early, not enough to override poor economics.
    if round_no <= 7 and novelty > 1.0:
        score += .018 * max(0.0, profit) * min(cap, 8.0)
    return score, raw, cap


def decide(observation):
    """Return one schema-valid action for the current ten-minute segment."""
    global _LAST_ROUND, _PENDING, _HISTORY
    try:
        obs = observation if isinstance(observation, dict) else {}
        round_no = int(obs.get("round", 1))
    except (TypeError, ValueError):
        obs, round_no = {}, 1
    if round_no == 1 and _LAST_ROUND != 0:
        _HISTORY = []
        _PENDING = None
    if round_no != _LAST_ROUND:
        _learn(obs.get("receipt", {}))
    _LAST_ROUND = round_no
    rack = obs.get("rack", {})
    if not isinstance(rack, dict):
        rack = {}

    # The opening handoff explicitly names the basic tee.  A modest coupon is
    # a safe first measurement and avoids an untested bundle at the opening.
    if round_no == 1 and not _HISTORY:
        action = {"item": "tee", "pair": None, "demo": "overview",
                  "price_yuan": 99, "coupon_yuan": 10}
        fair, peer = _peer_reference(obs, 99)
        raw = max(1.0, float(obs.get("online", 0) or 0) + .12 * float(obs.get("new_visitors", 0) or 0)) * _RATE["tee"]
        raw *= _clip(math.exp(-2.65 * (89.0 / max(1.0, fair) - 1.0)), .16, 2.25)
        _PENDING = {"item": "tee", "pair": None, "demo": "overview",
                    "net": 89, "raw": raw}
        return action

    best = None
    best_key = None
    # Consider every legal single and unordered bundle.  Bundle orientation is
    # selected by economics/demand, with a consistent ordering on exact ties.
    racks = [(x, None) for x in _ITEMS]
    racks += [(_ITEMS[i], _ITEMS[j]) for i in range(len(_ITEMS))
              for j in range(i + 1, len(_ITEMS))]
    for item, pair in racks:
        regular = _LIST[item] + (_LIST[pair] if pair else 0)
        cost = _COST[item] + (_COST[pair] if pair else 0)
        fair, peer = _peer_reference(obs, regular)
        nets = set()
        for f in (.70, .78, .84, .89, .94, .98, 1.00):
            nets.add(int(round(regular * f)))
        for f in (.88, .96, 1.04, 1.12):
            nets.add(int(round(fair * f)))
        # A competitor-aware test price, still bounded by the regular ticket.
        nets.add(int(round(min(regular, .98 * peer))))
        for net in sorted(nets):
            net = max(1, min(regular, int(net)))
            # Never knowingly cross far into negative unit economics.
            if net < .72 * cost + 8:
                continue
            demos = ("overview", "fit", "fabric", "styling") if pair else ("overview", "fit", "fabric")
            for demo in demos:
                result = _candidate(obs, item, pair, demo, net, rack, round_no)
                if result is None:
                    continue
                score, raw, cap = result
                # Prefer a simple rack when economic scores are effectively tied.
                simplicity = 0.0 if pair is None else .0001
                key = (score - simplicity, -net, item, pair or "", demo)
                if best_key is None or key > best_key:
                    best_key = key
                    best = (item, pair, demo, regular, net, raw)

    if best is None:
        # Defensive fallback: choose any nonzero stock and a valid positive net.
        item = next((x for x in _ITEMS if _capacity(x, None, rack) > 0), "tee")
        best = (item, None, "overview", _LIST[item], _LIST[item], 1.0)
    item, pair, demo, regular, net, raw = best
    _PENDING = {"item": item, "pair": pair, "demo": demo,
                "net": net, "raw": raw}
    return {"item": item, "pair": pair, "demo": demo,
            "price_yuan": int(regular), "coupon_yuan": int(regular - net)}
