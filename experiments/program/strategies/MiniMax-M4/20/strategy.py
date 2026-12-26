# -*- coding: utf-8 -*-
"""Adaptive policy for the second-hand phone acquisition market.

The policy deliberately uses only the standard library.  It keeps a small
online model of demand, conversion, condition mix and realised resale prices,
and converts that model into conservative quotes and capacity limits.
"""
import math

KEYS = ("desk1", "desk2", "visit1", "visit2", "mail1", "mail2")
HANDOFF = (12, 12, 32, 32, 20, 20)
EARLIEST = (1, 1, 1, 1, 2, 2)
MAX_SAFE = 9007199254740991
MAX_MONEY = 1000000000000

# grade order used internally is C, B, A (the action order is different).
PRIOR_Q = {
    0: (0.28, 0.45, 0.27),   # direct quote, internal C,B,A
    1: (0.15, 0.43, 0.42),   # clear report
    2: (0.37, 0.47, 0.16),   # review report
    3: (0.58, 0.32, 0.10),   # missing-information report
}
PRIOR_DEAL = {0: 0.78, 1: 0.90, 2: 0.68, 3: 0.50}
GROUP_ADJ = {0: 1.00, 1: 1.00, 2: 0.84, 3: 0.72}
GROUP_MARGIN = {0: 0.0, 1: -0.004, 2: 0.012, 3: 0.025}

_STATE = None


def _blank_stat():
    return {
        "contacts": 0, "alloc": 0, "consent": 0, "reports": 0,
        "apps": 0, "accepted": 0, "limit_reject": 0,
        "slot_reject": 0, "cash_reject": 0,
        "inspected": [0, 0, 0], "pending": 0, "rejected": 0,
        "acquired": 0, "purchase": 0, "intake": 0,
        "shipped": 0, "revenue": 0, "extra": 0, "fallback": 0,
        "initial": 0, "profit": 0.0,
    }


def _new_state():
    return {
        "last_round": 0,
        "last_obs": None,
        "last_action": None,
        "quote_info": [None] * 6,
        "row": [_blank_stat() for _ in range(6)],
        "grp": {},
        "organic": [30.0, 22.0, 16.0, 12.0, 24.0, 18.0],
        "yield": [0.80] * 6,
        "consent": [0.50] * 6,
        "app": [0.22] * 6,
        "accept": [1.0] * 6,
        "reach": [0.60] * 6,
        "pf": [1.0] * 6,
        "margin": [0.050] * 6,
        "promo_mult": [2.0] * 6,
        "promo_tries": [0] * 6,
        "sale_ratio": [0.97, 0.97],
        "fb_shipped": [0, 0],
        "fb_count": [0, 0],
        "fb_extra": [0, 0],
        "grp_ratio": {},
        "prev_reach": [0] * 6,
        "prev_reach_groups": [[0, 0, 0] for _ in range(6)],
        "demand_a": [-1.10] * 6,
        "demand_b": [0.35, 0.35],
        "demand_obs": [],
        "feedback_shipped": [-1] * 6,
        "grp_feedback_shipped": {},
        "report_counts": [[0, 0, 0] for _ in range(6)],
        "reach_counts": [[0, 0, 0] for _ in range(6)],
    }


def _ci(x, default=0, cap=MAX_SAFE):
    """Convert an arbitrary input to a bounded non-negative integer."""
    if isinstance(x, bool):
        return default
    try:
        value = int(x)
    except (TypeError, ValueError, OverflowError):
        return default
    if value < 0:
        return 0
    return min(value, cap)


def _vec(x, length, cap=MAX_MONEY):
    if not isinstance(x, (list, tuple)):
        return [0] * length
    return [_ci(x[k] if k < len(x) else 0, 0, cap) for k in range(length)]


def _canonical_observation(obs):
    """Return a fixed-shape copy, tolerating malformed optional containers."""
    if not isinstance(obs, dict):
        obs = {}
    raw_w = obs.get("wholesale")
    if isinstance(raw_w, (list, tuple)):
        wholesale = [_vec(raw_w[0] if len(raw_w) > 0 else None, 3),
                     _vec(raw_w[1] if len(raw_w) > 1 else None, 3)]
    else:
        wholesale = [[0, 0, 0], [0, 0, 0]]
    raw_slots = obs.get("inspection_slots")
    slots = _vec(raw_slots, 3, 1000000000)
    raw_channels = obs.get("channels")
    if not isinstance(raw_channels, dict):
        raw_channels = {}
    channels = {}
    for key in KEYS:
        ch = raw_channels.get(key)
        if not isinstance(ch, dict):
            ch = {}
        raw_peers = ch.get("peer_yuan")
        if isinstance(raw_peers, (list, tuple)):
            peers = [_vec(raw_peers[0] if len(raw_peers) > 0 else None, 3),
                     _vec(raw_peers[1] if len(raw_peers) > 1 else None, 3)]
        else:
            peers = [[0, 0, 0], [0, 0, 0]]
        channels[key] = {
            "contact_yuan": _ci(ch.get("contact_yuan"), 0, 1000000000),
            "positions": _ci(ch.get("positions"), 0, 1000000000),
            "peer_yuan": peers,
        }
    return {
        "round": min(28, max(1, _ci(obs.get("round"), 1))),
        "rounds": 28,
        "available_yuan": _ci(obs.get("available_yuan"), 0, MAX_SAFE),
        "held_fen": _ci(obs.get("held_fen"), 0, MAX_SAFE),
        "receivable_fen": _ci(obs.get("receivable_fen"), 0, MAX_SAFE),
        "remitted_fen": _ci(obs.get("remitted_fen"), 0, MAX_SAFE),
        "stock": _vec(obs.get("stock"), 6, 1000000000),
        "inspection_slots": slots,
        "wholesale": wholesale,
        "remittance_days": [2, 3, 2],
        "channels": channels,
        "receipt": obs.get("receipt") if isinstance(obs.get("receipt"), dict) else {},
    }


def _num(x, default=0):
    if isinstance(x, bool):
        return default
    try:
        return int(x)
    except (TypeError, ValueError, OverflowError):
        return default


def _add_flow(stat, f):
    """Add one flow vector (13 values) to a statistic."""
    if not isinstance(f, (list, tuple)) or len(f) < 13:
        return
    for k in range(3):
        # Receipt order is A,B,C; internal order is C,B,A.
        stat["inspected"][k] += max(0, _num(f[2 - k]))
    stat["pending"] += max(0, _num(f[3]))
    stat["rejected"] += max(0, _num(f[4]))
    stat["acquired"] += max(0, _num(f[5]))
    stat["purchase"] += max(0, _num(f[6]))
    stat["intake"] += max(0, _num(f[7]))
    stat["shipped"] += max(0, _num(f[8]))
    stat["revenue"] += max(0, _num(f[9]))
    stat["extra"] += max(0, _num(f[10]))
    stat["fallback"] += max(0, _num(f[11]))
    stat["initial"] += max(0, _num(f[12]))
    # This is an operating-margin accumulator.  It becomes useful only once
    # the statistic has observed some shipments.
    stat["profit"] += (0.985 * max(0, _num(f[9]))
                       - max(0, _num(f[6])) - max(0, _num(f[7]))
                       - 14 * max(0, _num(f[8]))
                       - 18 * max(0, _num(f[4])))


def _ref_value(stat, wholesale, model):
    counts = stat["inspected"]
    n = sum(counts)
    q = PRIOR_Q[0]
    vals = []
    for k in range(3):
        vals.append((counts[k] + 4.0 * q[k]) / (n + 4.0))
    w = wholesale[model] if isinstance(wholesale, list) else [0, 0, 0]
    # Wholesale is reported A,B,C while internal grades are C,B,A.
    return sum(vals[k] * max(0, _num(w[2 - k])) for k in range(3))


def _update_ratio(store, key, stat, f, wholesale, model, weight=0.25):
    shipped = max(0, _num(f[8])) if isinstance(f, (list, tuple)) and len(f) >= 13 else 0
    fallback = max(0, _num(f[11])) if isinstance(f, (list, tuple)) and len(f) >= 13 else 0
    revenue = max(0, _num(f[9])) if isinstance(f, (list, tuple)) and len(f) >= 13 else 0
    regular = shipped - fallback
    if regular < 2:
        return
    ref = _ref_value(stat, wholesale, model)
    if ref <= 0:
        return
    # The fallback contract is normally 65% or 85% of the reference.  Use a
    # middle value here; the observed ratio is only a broad calibration.
    fallback_revenue = fallback * ref * 0.82
    regular_revenue = max(0.0, revenue - fallback_revenue)
    ratio = regular_revenue / (regular * ref)
    ratio = min(1.30, max(0.50, ratio))
    if isinstance(store, list):
        old = store[key]
        store[key] = ratio if old is None else (1.0 - weight) * old + weight * ratio
        return
    old = store.get(key)
    if old is None:
        store[key] = ratio
    else:
        store[key] = (1.0 - weight) * old + weight * ratio


def _process_receipt(obs, st):
    rec = obs.get("receipt") if isinstance(obs, dict) else None
    if not isinstance(rec, dict) or not isinstance(rec.get("panel"), list):
        return
    panel = rec.get("panel")
    flow = rec.get("flow") if isinstance(rec.get("flow"), list) else []
    old_reach = list(st["prev_reach"])
    old_reach_groups = [list(x) for x in st["prev_reach_groups"]]
    prev_info = st["quote_info"]
    last_obs = st["last_obs"]
    wholesale = None
    if isinstance(last_obs, dict):
        wholesale = last_obs.get("wholesale")
    if wholesale is None:
        wholesale = obs.get("wholesale", [[0, 0, 0], [0, 0, 0]])

    for i in range(6):
        p = panel[i] if i < len(panel) and isinstance(panel[i], (list, tuple)) else []
        if len(p) < 15:
            p = list(p) + [0] * (15 - len(p))
        p = [max(0, _num(x)) for x in p[:15]]
        stat = st["row"][i]
        stat["contacts"] += p[1]
        stat["alloc"] += p[0]
        stat["consent"] += p[2]
        stat["reports"] += p[3]
        stat["apps"] += p[4]
        stat["accepted"] += p[11]
        stat["limit_reject"] += p[12]
        stat["slot_reject"] += p[13]
        stat["cash_reject"] += p[14]
        for g in range(3):
            st["report_counts"][i][g] += p[5 + g]
            st["reach_counts"][i][g] += p[8 + g]

        # Promotion yield and organic traffic.
        base_contacts = max(0, p[1] - old_reach[i])
        if p[0] > 0:
            estimate = (base_contacts - st["organic"][i]) / float(p[0])
            estimate = min(3.0, max(0.05, estimate))
            st["yield"][i] = 0.70 * st["yield"][i] + 0.30 * estimate
            st["organic"][i] = 0.90 * st["organic"][i] + 0.10 * max(0.0, base_contacts - p[0] * st["yield"][i])
            st["promo_tries"][i] += 1
        else:
            st["organic"][i] = 0.70 * st["organic"][i] + 0.30 * float(base_contacts)

        if base_contacts > 0:
            st["consent"][i] = 0.75 * st["consent"][i] + 0.25 * min(1.0, p[2] / float(base_contacts))
        if p[3] > 0:
            st["reach"][i] = 0.70 * st["reach"][i] + 0.30 * (sum(p[8:11]) / float(p[3]))

        info = prev_info[i] if i < len(prev_info) else None
        active = bool(info and info.get("active"))
        groups = info.get("groups", {}) if info else {}
        # Follow-up report owners are already part of the de-duplicated daily
        # contact count, so they must not be added a second time.
        direct_eligible = max(0, p[1] - old_reach[i] - p[3]) if groups.get(0) else 0
        report_eligible = sum(old_reach_groups[i][g - 1]
                              for g in (1, 2, 3) if groups.get(g))
        pool = direct_eligible + report_eligible
        # p4 counts first-choice applications only; p11 includes transfers.
        # Rejected transfers are included in p12..p14, so their sum is the
        # total application count for demand and capacity forecasting.
        total_apps = p[11] + p[12] + p[13] + p[14]
        if active and pool > 0:
            st["app"][i] = 0.70 * st["app"][i] + 0.30 * min(1.0, total_apps / float(pool))
        if active and info is not None:
            # p1 contains today's de-duplicated contacts (including reachable
            # report owners), while p3 received a report and no formal quote.
            direct_eligible = max(0, p[1] - old_reach[i] - p[3]) if groups.get(0) else 0
            report_eligible = sum(old_reach_groups[i][g - 1]
                                  for g in (1, 2, 3) if groups.get(g))
            eligible = direct_eligible + report_eligible
            if eligible > 0:
                st["demand_obs"].append((i, eligible, min(eligible, total_apps),
                                         float(info.get("x", 0.0))))

        # There is no stochastic post-application acceptance stage: all
        # non-acceptances are explicitly attributed to limit, slot or cash.
        st["accept"][i] = 1.0

        # The demand optimiser owns the peer-price factor.  Keep only a slow
        # realised-economics feedback for the reserve margin; application and
        # capacity signals are already handled by the fitted demand model.
        if active:
            direct_pool = max(0, p[1] - p[3])
            inspected = sum(stat["inspected"])
            realised = (inspected > 0 and stat["shipped"] >= 4
                        and stat["shipped"] >= 0.8 * stat["acquired"])
            if realised and stat["shipped"] != st["feedback_shipped"][i]:
                st["feedback_shipped"][i] = stat["shipped"]
                unit_profit = stat["profit"] / float(inspected)
                if unit_profit < 0:
                    st["margin"][i] = min(0.18, st["margin"][i] + 0.012)
                elif (unit_profit > 0.11 * max(1.0, _ref_value(stat, wholesale, i % 2))
                      and direct_pool > 0 and total_apps == 0):
                    st["margin"][i] = max(0.012, st["margin"][i] - 0.004)

        if i < len(flow) and isinstance(flow[i], (list, tuple)):
            f = list(flow[i][:13])
            if len(f) < 13:
                f.extend([0] * (13 - len(f)))
            _add_flow(stat, f)
            _update_ratio(st["sale_ratio"], i % 2, stat, f, wholesale, i % 2)
            model = i % 2
            shipped = max(0, _num(f[8]))
            fallback = min(shipped, max(0, _num(f[11])))
            extra = min(fallback, max(0, _num(f[10])))
            st["fb_shipped"][model] += shipped
            st["fb_count"][model] += fallback
            st["fb_extra"][model] += extra

        st["prev_reach"][i] = sum(p[8:11])
        st["prev_reach_groups"][i] = list(p[8:11])

    # Lots carry the quote-group attribution that the row flow does not.
    lots = rec.get("lots") if isinstance(rec.get("lots"), list) else []
    for lot in lots:
        if not isinstance(lot, (list, tuple)) or len(lot) < 16:
            continue
        i = _num(lot[1], -1)
        g = _num(lot[2], -1)
        if i < 0 or i > 5 or g < 0 or g > 3:
            continue
        f = list(lot[3:16])
        if len(f) < 13:
            f.extend([0] * (13 - len(f)))
        key = (i, g)
        if key not in st["grp"]:
            st["grp"][key] = _blank_stat()
        gs = st["grp"][key]
        _add_flow(gs, f)
        _update_ratio(st["grp_ratio"], key, gs, f, wholesale, i % 2, 0.35)

    # A clearly negative realised group should not be allowed to consume
    # capacity at the same price again.
    for i in range(6):
        for g in range(4):
            gs = st["grp"].get((i, g))
            if not gs or gs["shipped"] < 3 or gs["shipped"] < 0.8 * gs["acquired"]:
                continue
            n = sum(gs["inspected"])
            if n <= 0:
                continue
            key = (i, g)
            if gs["shipped"] == st["grp_feedback_shipped"].get(key, -1):
                continue
            st["grp_feedback_shipped"][key] = gs["shipped"]
            if gs["profit"] / float(n) < 0:
                st["margin"][i] = min(0.16, st["margin"][i] + 0.010)


def _group_stat(st, i, g):
    gs = st["grp"].get((i, g))
    if gs is not None and (g != 0 or sum(gs["inspected"]) >= 4):
        return gs
    if g == 0:
        return st["row"][i]
    return gs


def _params(st, i, g, obs):
    """Return (grade probabilities, deal probability, resale ratio)."""
    src = _group_stat(st, i, g)
    if src is None:
        src = _blank_stat()
    counts = src["inspected"]
    n = sum(counts)
    prior = PRIOR_Q[g]
    q = [(counts[k] + 4.0 * prior[k]) / (n + 4.0) for k in range(3)]
    acquired = src["acquired"]
    inspected = max(0, sum(counts))
    deal = (acquired + 5.0 * PRIOR_DEAL[g]) / (inspected + 5.0)
    model = i % 2
    regular_ratio = st["sale_ratio"][model]
    regular_adj = GROUP_ADJ[g]
    gr = st["grp_ratio"].get((i, g))
    if gr is not None and src["shipped"] >= 4:
        regular_ratio = gr
        regular_adj = 1.0
    # Unsold lots reach the day-3 closing contract.  Its price is 85% of the
    # reference, or 65% when an additional review deduction is present.
    fallback_rate = ((st["fb_count"][model] + 3.0 * 0.15)
                     / (st["fb_shipped"][model] + 3.0))
    extra_rate = ((st["fb_extra"][model] + 2.0 * 0.20)
                  / (st["fb_count"][model] + 2.0))
    fallback_ratio = 0.85 - 0.20 * extra_rate
    ratio = ((1.0 - fallback_rate) * regular_ratio * regular_adj
             + fallback_rate * fallback_ratio * GROUP_ADJ[g])
    if (src["shipped"] >= 3 and src["shipped"] >= 0.8 * src["acquired"]
            and inspected > 0):
        if src["profit"] / float(inspected) < 0:
            ratio *= 0.90
    ratio = min(1.30, max(0.40, ratio))
    return q, min(0.98, max(0.20, deal)), ratio


def _payouts(table):
    if table is None:
        return None
    floor = _num(table[0])
    return [floor, floor + _num(table[2]), floor + _num(table[1])]  # C, B, A


def _expected_profit(st, i, g, table, obs):
    if table is None:
        return -1.0e18
    q, deal, ratio = _params(st, i, g, obs)
    w = obs.get("wholesale", [[0, 0, 0], [0, 0, 0]])
    model = i % 2
    vals = _payouts(table)
    h = HANDOFF[i]
    total = 0.0
    for k in range(3):
        revenue = max(0, _num(w[model][2 - k])) * ratio
        total += q[k] * (0.985 * revenue - vals[k] - h - 15 - 14)
    return deal * total - (1.0 - deal) * (h + 15 + 18)


def _sigmoid(x):
    return 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, x))))


def _table_x(table, peers, q):
    """Weighted log quote/peer ratio; one unit is roughly a 5% price gap."""
    if table is None or not isinstance(peers, list) or len(peers) < 2:
        return None
    vals = _payouts(table)
    total = 0.0
    weighted = 0.0
    for k in range(3):
        peer_index = 2 - k
        peer = max(_num(peers[0][peer_index]), _num(peers[1][peer_index]))
        if peer <= 0 or vals[k] <= 0:
            continue
        z = 20.0 * math.log(vals[k] / float(peer))
        z = min(4.0, max(-4.0, z))
        weighted += q[k] * z
        total += q[k]
    if total <= 0:
        return None
    return weighted / total


def _blended_x(row_tables, peers, pools):
    total = 0.0
    weighted = 0.0
    for g in range(4):
        if row_tables.get(g) is None or pools.get(g, 0) <= 0:
            continue
        x = _table_x(row_tables[g], peers, PRIOR_Q[g])
        if x is None:
            continue
        weighted += pools[g] * x
        total += pools[g]
    if total <= 0:
        return 0.0
    return weighted / total


def _solve_linear(matrix, rhs):
    n = len(rhs)
    a = [list(matrix[r]) + [float(rhs[r])] for r in range(n)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[pivot][col]) < 1e-12:
            a[pivot][col] = 1e-12
        a[col], a[pivot] = a[pivot], a[col]
        div = a[col][col]
        for c in range(col, n + 1):
            a[col][c] /= div
        for r in range(n):
            if r == col:
                continue
            factor = a[r][col]
            if factor == 0.0:
                continue
            for c in range(col, n + 1):
                a[r][c] -= factor * a[col][c]
    return [a[r][n] for r in range(n)]


def _fit_demand(st):
    obs = st.get("demand_obs", [])
    if not obs:
        return
    prior = [-1.10] * 6 + [0.35, 0.35]
    precision = [0.60] * 6 + [3.0, 3.0]
    theta = list(prior)
    for _ in range(18):
        grad = [precision[k] * (theta[k] - prior[k]) for k in range(8)]
        hess = [[0.0] * 8 for _ in range(8)]
        for k in range(8):
            hess[k][k] = precision[k]
        for i, n, apps, x in obs:
            if n <= 0:
                continue
            m = i % 2
            x = min(4.0, max(-4.0, x))
            p = _sigmoid(theta[i] + theta[6 + m] * x)
            r = n * p - apps
            w = n * p * (1.0 - p)
            grad[i] += r
            grad[6 + m] += r * x
            hess[i][i] += w
            hess[i][6 + m] += w * x
            hess[6 + m][i] += w * x
            hess[6 + m][6 + m] += w * x * x
        delta = _solve_linear(hess, grad)
        largest = 0.0
        for k in range(8):
            step = max(-1.5, min(1.5, delta[k]))
            theta[k] -= step
            largest = max(largest, abs(step))
        for i in range(6):
            theta[i] = min(2.0, max(-5.0, theta[i]))
        for m in range(2):
            theta[6 + m] = min(2.50, max(0.05, theta[6 + m]))
        if largest < 1e-7:
            break
    st["demand_a"] = theta[:6]
    st["demand_b"] = theta[6:]


def _choose_tables(st, i, obs, round_no, capacity):
    """Choose a peer-price factor using the learned demand response."""
    ch = obs.get("channels", {}).get(KEYS[i], {})
    peers = ch.get("peer_yuan", [[0, 0, 0], [0, 0, 0]])
    pools = {0: max(1.0, st["organic"][i])}
    for g in (1, 2, 3):
        pools[g] = float(st["prev_reach_groups"][i][g - 1])
    old_factor = st["pf"][i]
    best = None
    candidates = [0.75 + 0.025 * k for k in range(19)]
    # Small deterministic exploration identifies elasticity before relying on
    # the optimiser.  It is skipped late in the horizon.
    forced = None
    if round_no <= 6:
        forced = (0.825, 0.900, 0.975, 1.050, 1.125, 1.000)[(i + round_no - 1) % 6]
    for factor in candidates:
        if forced is not None and abs(factor - forced) > 1e-9:
            continue
        st["pf"][i] = factor
        row = {g: _make_quote(st, i, g, obs) for g in range(4)}
        active = [g for g in range(4) if row[g] is not None]
        if not active:
            continue
        x = _blended_x(row, peers, pools)
        rate = _sigmoid(st["demand_a"][i] + st["demand_b"][i % 2] * x)
        total_pool = sum(pools[g] for g in active)
        if total_pool <= 0:
            continue
        unit = sum(pools[g] * _expected_profit(st, i, g, row[g], obs) for g in active) / total_pool
        if unit <= 0:
            continue
        apps = total_pool * rate
        objective = min(apps, max(1.0, capacity)) * unit
        if forced is not None:
            objective *= 1.0 - 0.20 * min(1.0, abs(factor - forced) / 0.10)
        if best is None or objective > best[0]:
            best = (objective, row, unit, x, factor)
    if best is None:
        st["pf"][i] = old_factor
        row = {g: None for g in range(4)}
        return row, 0.0, 0.0
    st["pf"][i] = best[4]
    return best[1], best[2], best[3]


def _make_quote(st, i, g, obs):
    q, deal, ratio = _params(st, i, g, obs)
    w = obs.get("wholesale", [[0, 0, 0], [0, 0, 0]])
    ch = obs.get("channels", {}).get(KEYS[i], {})
    peers = ch.get("peer_yuan", [[0, 0, 0], [0, 0, 0]])
    model = i % 2
    h = HANDOFF[i]
    margin = st["margin"][i] + GROUP_MARGIN[g]
    margin = min(0.16, max(0.012, margin))
    factor = st["pf"][i]
    if g == 1:
        factor += 0.012
    elif g == 2:
        factor -= 0.10
    elif g == 3:
        factor -= 0.22
    factor = min(1.12, max(0.50, factor))

    desired = []
    for k in range(3):
        revenue = max(0, _num(w[model][2 - k])) * ratio
        target = max(15.0, margin * revenue)
        return_cost = h + 15 + 18
        requirement = h + 15 + 14 + target
        requirement += (1.0 - deal) * return_cost / max(deal, 0.30)
        cap = int(math.floor(0.985 * revenue - requirement))
        if cap < 1:
            return None
        peer_index = 2 - k
        p1 = max(0, _num(peers[0][peer_index])) if isinstance(peers, list) and len(peers) > 0 else 0
        p2 = max(0, _num(peers[1][peer_index])) if isinstance(peers, list) and len(peers) > 1 else 0
        peer = max(p1, p2)
        if peer <= 0:
            price = int(cap * 0.85)
        else:
            price = int(math.floor(peer * factor))
        price = min(cap, max(1, price))
        desired.append(price)

    # The schema has one floor and two non-negative additions.  Lowering the
    # floor when necessary preserves the intended A/B/C ordering.
    pc, pb, pa = desired
    floor = min(pc, pb, pa)
    table = [int(floor), int(max(0, pa - floor)), int(max(0, pb - floor))]
    if _expected_profit(st, i, g, table, obs) <= 0:
        return None
    return table


def _active_value(st, i, tables, obs):
    vals = []
    for g, table in tables.items():
        if table is not None:
            vals.append(_expected_profit(st, i, g, table, obs))
    if not vals:
        return 0.0
    return max(1.0, max(vals))


def _allocate_slots(desired, eligible, values, total, weights=None, mail_cap=None):
    """Ration shared inspection capacity without starving every low-score row."""
    out = [0] * 6
    total = max(0, int(total))
    if total <= 0:
        return out
    weights = weights or [1.0] * 6
    active = [i for i in range(6) if desired[i] > 0 and eligible[i] > 0]
    if not active:
        return out
    remaining = total
    mail_cap = total if mail_cap is None else max(0, int(mail_cap))
    mail_used = 0
    base = min(2, total // len(active))
    for i in active:
        n = min(desired[i], eligible[i], base)
        if i >= 4:
            n = min(n, max(0, mail_cap - mail_used))
            mail_used += n
        out[i] = n
        remaining -= n
    # Marginal-value greedy allocation.  The denominator gives diminishing
    # returns and therefore a demand/value proportional split rather than a
    # winner-take-all allocation.
    guard = 0
    while remaining > 0 and guard < 60000:
        guard += 1
        best = -1
        best_score = -1.0
        for i in active:
            if out[i] >= desired[i] or out[i] >= eligible[i]:
                continue
            if i >= 4 and mail_used >= mail_cap:
                continue
            score = values[i] * max(0.05, weights[i]) / float(out[i] + 1)
            if score > best_score:
                best_score = score
                best = i
        if best < 0:
            break
        out[best] += 1
        if best >= 4:
            mail_used += 1
        remaining -= 1
    if remaining > 0:
        # Large calendars are unlikely, but retain linear-time behaviour.
        order = sorted(active, key=lambda i: values[i] * max(0.05, weights[i]), reverse=True)
        for i in order:
            n = min(desired[i] - out[i], eligible[i] - out[i], remaining)
            if i >= 4:
                n = min(n, max(0, mail_cap - mail_used))
            if n > 0:
                out[i] += n
                if i >= 4:
                    mail_used += n
                remaining -= n
            if remaining <= 0:
                break
    return out


def _allocate_cash(limits, freezes, values, cash):
    out = [0] * 6
    remaining = max(0, int(cash))
    active = [i for i in range(6) if limits[i] > 0 and freezes[i] > 0]
    order = sorted(active, key=lambda i: values[i] / max(1.0, freezes[i]), reverse=True)
    for i in order:
        if remaining >= freezes[i]:
            out[i] = 1
            remaining -= freezes[i]
    guard = 0
    while remaining > 0 and guard < 60000:
        guard += 1
        best = -1
        best_score = -1.0
        for i in active:
            if out[i] >= limits[i] or freezes[i] > remaining:
                continue
            score = values[i] / (max(1.0, freezes[i]) * float(out[i] + 1))
            if score > best_score:
                best_score = score
                best = i
        if best < 0:
            break
        out[best] += 1
        remaining -= freezes[best]
    if remaining > 0:
        for i in order:
            n = min(limits[i] - out[i], remaining // max(1, freezes[i]))
            if n > 0:
                out[i] += n
                remaining -= n * freezes[i]
    return out


def _instruction_valid(x):
    if not isinstance(x, dict):
        return False
    for k, v in x.items():
        if k not in ("budget", "checks", "limit", "direct", "clear", "review", "missing"):
            return False
        if k in ("budget", "checks", "limit"):
            if isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > MAX_SAFE:
                return False
        elif v is not None:
            if not isinstance(v, list) or len(v) != 3:
                return False
            if any(isinstance(a, bool) or not isinstance(a, int)
                   or a < 0 or a > MAX_SAFE for a in v):
                return False
            if v[0] + v[1] > MAX_SAFE or v[0] + v[2] > MAX_SAFE:
                return False
    return True


def decide(observation):
    """Return one action object for the current opening observation."""
    global _STATE
    observation = _canonical_observation(observation)
    round_no = observation["round"]
    if _STATE is None or round_no <= _STATE["last_round"]:
        _STATE = _new_state()
    st = _STATE
    _process_receipt(observation, st)
    _fit_demand(st)

    available = max(0, _num(observation.get("available_yuan")))
    slots_raw = observation.get("inspection_slots", [0, 0, 0])
    slots = [max(0, _num(slots_raw[k])) if isinstance(slots_raw, list) and k < len(slots_raw) else 0
             for k in range(3)]
    slot_total = sum(slots)
    channels = observation.get("channels", {})

    # 1. Quotes for the direct pool and the three report pools.  Capacity is
    # shared, so use a conservative per-row target when prices are optimised.
    fair_capacity = max(3.0, 0.80 * slot_total / 6.0)
    tables = []
    values = []
    quote_x = [0.0] * 6
    rates = [0.0] * 6
    for i in range(6):
        row_tables, value, x = _choose_tables(st, i, observation, round_no, fair_capacity)
        # Missing-information leads are disabled after repeated poor outcomes.
        if row_tables[3] is not None:
            gs = st["grp"].get((i, 3))
            if gs is not None and sum(gs["inspected"]) >= 5:
                if gs["acquired"] / float(max(1, sum(gs["inspected"]))) < 0.30:
                    row_tables[3] = None
        tables.append(row_tables)
        values.append(value)
        quote_x[i] = x
        model_rate = _sigmoid(st["demand_a"][i] + st["demand_b"][i % 2] * x)
        # The fitted curve is useful for comparing nearby prices, but its level
        # can drift when contacts and promotion are correlated.  Operational
        # spending therefore uses the conservative receipt-based rate as an
        # upper bound rather than trusting an extrapolated level.
        observed_cap = min(0.45, max(0.10, 1.20 * st["app"][i] + 0.02))
        rates[i] = min(model_rate, observed_cap)

    # Decide how many consented leads should be diverted into pre-checks.  A
    # checked owner cannot receive today's quote, so compare immediate value
    # with the expected value of a reachable report tomorrow.
    check_share = [0.0] * 6
    report_prior = (0.40, 0.35, 0.25)
    for i in range(6):
        direct_table = tables[i][0]
        # Even when adverse selection makes the direct pool unprofitable, a
        # report can separate clear devices from risky ones tomorrow.
        report_tables = {}
        for g in (1, 2, 3):
            table = tables[i][g]
            if table is None:
                table = _make_quote(st, i, g, observation)
            report_tables[g] = table
        if direct_table is None and not any(report_tables.values()):
            continue
        rate = rates[i]
        direct_value = (rate * _expected_profit(st, i, 0, direct_table, observation)
                        if direct_table is not None else 0.0)
        total_reports = sum(st["report_counts"][i])
        report_value = 0.0
        for g in range(3):
            prob = (st["report_counts"][i][g] + 6.0 * report_prior[g]) / (total_reports + 6.0)
            reach = (st["reach_counts"][i][g] + 2.0 * 0.60) / (st["report_counts"][i][g] + 2.0)
            table = report_tables[g + 1]
            if table is not None:
                report_value += prob * reach * rate * _expected_profit(st, i, g + 1, table, observation)
        report_value = 0.92 * report_value - 9.0
        if direct_table is None:
            if report_value > 0:
                check_share[i] = 1.0
        elif report_value > 1.05 * direct_value:
            check_share[i] = 1.0
        elif report_value > 0.85 * direct_value:
            check_share[i] = 0.5
        # Keep a small experiment until category economics are observed.
        if round_no <= 12 and any(report_tables.values()):
            check_share[i] = max(check_share[i], 0.15)

    # 2. Baseline demand and capacity.  This first allocation is used only to
    # decide which rows have room for paid traffic; it is recomputed below.
    base_accept = [0.0] * 6
    for i in range(6):
        if not any(tables[i][g] is not None for g in range(4)):
            continue
        report_pool = sum(st["prev_reach_groups"][i][g - 1]
                          for g in (1, 2, 3) if tables[i][g] is not None)
        base_accept[i] = (st["organic"][i] + report_pool) * rates[i] * st["accept"][i]
    base_desired = [max(30, int(math.ceil(x * 4.0 + 20.0))) if x > 0 else 0
                    for x in base_accept]
    eligible = [sum(slots) if EARLIEST[i] == 1 else slots[1] + slots[2] for i in range(6)]
    slot_cap = int(slot_total * 1.10)
    mail_cap = slots[1] + slots[2]
    limits = _allocate_slots(base_desired, eligible, values, slot_cap, base_accept, mail_cap)

    raw_budget = [0] * 6
    raw_checks = [0] * 6
    pred_contacts = list(st["organic"])
    expected_accept = list(base_accept)

    # Two passes couple promotion, checks and the shared calendar.  Paid
    # activity is never sent to a row that has no appointment capacity.
    for _pass in range(2):
        raw_budget = [0] * 6
        for i in range(6):
            if limits[i] <= 0 or values[i] <= 0:
                continue
            ch = channels.get(KEYS[i], {}) if isinstance(channels, dict) else {}
            price = max(0, _num(ch.get("contact_yuan")))
            positions = max(0, _num(ch.get("positions")))
            if price <= 0 or positions <= 0:
                continue
            lead_value = rates[i] * st["accept"][i] * values[i]
            if st["promo_tries"][i] == 0:
                w = observation.get("wholesale", [[0, 0, 0], [0, 0, 0]])
                avg_w = sum(max(0, _num(x)) for x in w[i % 2]) / 3.0
                lead_value = max(lead_value, 0.025 * avg_w)
            per_position = max(0.02, st["yield"][i] * rates[i] * st["accept"][i] * 0.55)
            room = max(0.0, limits[i] - 1.25 * base_accept[i])
            useful = int(math.ceil(room / per_position)) if room > 0 else 0
            useful = min(positions, useful)
            if useful <= 0:
                continue
            if st["promo_tries"][i] < 3 and round_no <= 26:
                target_positions = min(useful, 4 + 4 * st["promo_tries"][i])
                experiment_cap = 1800
                if price > experiment_cap:
                    continue
                raw_budget[i] = int(min(price * target_positions, experiment_cap))
                continue
            if price * 1.35 > lead_value * max(0.05, st["yield"][i]):
                continue
            raw_budget[i] = int(price * useful)

        pred_contacts = [0.0] * 6
        for i in range(6):
            ch = channels.get(KEYS[i], {}) if isinstance(channels, dict) else {}
            price = max(0, _num(ch.get("contact_yuan")))
            positions = max(0, _num(ch.get("positions")))
            bought = min(float(positions), raw_budget[i] / float(price)) if price > 0 else 0.0
            pred_contacts[i] = max(0.0, st["organic"][i] + st["yield"][i] * bought)

        raw_checks = [0] * 6
        if round_no < 28:
            pressure = slot_total <= 0 or available < 50000
            for i in range(6):
                if check_share[i] <= 0:
                    continue
                frac = check_share[i]
                if pressure:
                    frac *= 0.60
                raw_checks[i] = int(math.floor(pred_contacts[i] * st["consent"][i] * frac * 0.90))
            total_checks = sum(raw_checks)
            if total_checks > 600:
                scale = 600.0 / float(total_checks)
                raw_checks = [int(math.floor(x * scale)) for x in raw_checks]

        # Keep the authorisation comfortably below available cash.
        auth_cap = int(available * 0.90)
        auth_need = sum(raw_budget) + 9 * sum(raw_checks)
        if auth_need > auth_cap and auth_need > 0:
            scale = auth_cap / float(auth_need)
            raw_budget = [int(math.floor(x * scale)) for x in raw_budget]
            raw_checks = [int(math.floor(x * scale)) for x in raw_checks]
        while sum(raw_budget) + 9 * sum(raw_checks) > available:
            j = max(range(6), key=lambda k: raw_budget[k] + 9 * raw_checks[k])
            if raw_budget[j] > 0:
                raw_budget[j] -= 1
            elif raw_checks[j] > 0:
                raw_checks[j] -= 1
            else:
                break

        expected_accept = [0.0] * 6
        desired = [0] * 6
        for i in range(6):
            if not any(tables[i][g] is not None for g in range(4)):
                continue
            checked_fraction = min(st["consent"][i],
                                  raw_checks[i] / max(1.0, pred_contacts[i]))
            pool = pred_contacts[i] * (1.0 - checked_fraction)
            for g in (1, 2, 3):
                if tables[i][g] is not None:
                    pool += st["prev_reach_groups"][i][g - 1]
            expected_accept[i] = pool * rates[i] * st["accept"][i]
            desired[i] = max(30, int(math.ceil(expected_accept[i] * 4.0 + 20.0)))
        limits = _allocate_slots(desired, eligible, values, slot_cap, expected_accept, mail_cap)

    # Final hard coupling: no paid request survives on a zero-capacity row.
    for i in range(6):
        if limits[i] <= 0:
            raw_budget[i] = 0
        if check_share[i] <= 0:
            raw_checks[i] = 0

    freezes = [1] * 6
    for i in range(6):
        active_tables = [tables[i][g] for g in range(4) if tables[i][g] is not None]
        if not active_tables:
            continue
        max_payout = max(max(_payouts(t)) for t in active_tables)
        freezes[i] = max_payout + HANDOFF[i] + 15 + 18

    planned_cost = 0
    for i in range(6):
        ch = channels.get(KEYS[i], {}) if isinstance(channels, dict) else {}
        price = max(0, _num(ch.get("contact_yuan")))
        positions = max(0, _num(ch.get("positions")))
        planned_cost += min(raw_budget[i], price * positions)
    planned_cost += 9 * sum(raw_checks)
    booking_cash = int(max(0, available - planned_cost) * 0.94)
    # Cash is likewise a cap: accepting less than the full freeze is safe, so
    # retain headroom for demand noise.  Actual spending still cannot exceed
    # available cash because the server checks every appointment sequentially.
    limits = _allocate_cash(limits, freezes, values, booking_cash)
    for i in range(6):
        if limits[i] <= 0:
            raw_budget[i] = 0
        if check_share[i] <= 0:
            raw_checks[i] = 0

    action = {}
    quote_info = [None] * 6
    for i in range(6):
        groups = {g: tables[i][g] is not None for g in range(4)}
        active = any(groups.values()) and limits[i] > 0
        if not active:
            groups = {g: False for g in range(4)}
        if not active and raw_budget[i] <= 0 and raw_checks[i] <= 0:
            continue
        ins = {}
        if raw_budget[i] > 0:
            ins["budget"] = int(raw_budget[i])
        if raw_checks[i] > 0:
            ins["checks"] = int(raw_checks[i])
        if active:
            ins["limit"] = int(max(0, limits[i]))
            ins["direct"] = tables[i][0]
            ins["clear"] = tables[i][1]
            ins["review"] = tables[i][2]
            ins["missing"] = tables[i][3]
        elif raw_checks[i] > 0:
            # Checks without a quote are still useful only if a later report
            # pool can be quoted; retain a zero limit and no price tables.
            ins["limit"] = 0
        if not _instruction_valid(ins):
            # This should never happen, but a malformed action is worse than
            # skipping a row.
            continue
        action[KEYS[i]] = ins
        quote_info[i] = {
            "active": active,
            "groups": groups,
            "limit": int(max(0, limits[i])) if active else 0,
            "tables": dict(tables[i]),
            "x": float(quote_x[i]),
        }

    # Last-resort validity check for the complete action.
    if sum(_num(v.get("budget")) for v in action.values()) + 9 * sum(_num(v.get("checks")) for v in action.values()) > available:
        action = {}
        quote_info = [None] * 6

    st["last_action"] = action
    st["last_obs"] = observation
    st["last_round"] = round_no
    st["quote_info"] = quote_info
    return action
