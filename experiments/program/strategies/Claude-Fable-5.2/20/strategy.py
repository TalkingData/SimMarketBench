# -*- coding: utf-8 -*-
# Adaptive strategy for the used-phone recycling market.
# Uses only the Python standard library.

import math

KEYS = ('desk1', 'desk2', 'visit1', 'visit2', 'mail1', 'mail2')
ROW_MODEL = (0, 1, 0, 1, 0, 1)
HANDOVER_FEE = (12, 12, 32, 32, 20, 20)
# handover + inspection 15 + clearing/shipping 14
BASE_FEE = tuple(x + 15 + 14 for x in HANDOVER_FEE)
MAXV = 9007199254740991

G_KEYS = ('direct', 'clear', 'review', 'missing')

_STATE = {}


def _as_int(x, default=0):
    try:
        if isinstance(x, bool):
            return int(x)
        return int(x)
    except Exception:
        return default


def _as_float(x, default=0.0):
    try:
        if isinstance(x, bool):
            return float(x)
        return float(x)
    except Exception:
        return default


def _clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _safe_list(seq, n, fill=0):
    if not isinstance(seq, (list, tuple)):
        return [fill] * n
    out = []
    for j in range(n):
        out.append(_as_int(seq[j], fill) if j < len(seq) else fill)
    return out


def _init_state():
    st = {
        'round': 0,
        'last_action': None,
        'prev_obs': None,
        'last_receipt_day': None,
        'last_direct_quoted': [False] * 6,
        'base_resale_factor': 0.98,   # expected gross resale / wholesale reference
        'group_mult': [1.0, 1.0, 0.88, 0.94],
        'check_frac': 0.25,
        'cum_reports': 0,
        'cum_contactables': 0,
        'promo_scale': 1.0,
        'slot_cap_daily': None,
        'rows': [],
    }
    for _i in range(6):
        st['rows'].append({
            'premium': 0.003,     # fractional premium over best peer quote
            'margin': 0.004,      # fractional safety margin relative to W
            'contacts_hist': [],  # list of (promo_positions, contacts)
            'contacts_total': 0,
            'purchases_total': 0,
            'direct_offers': 0,
            'group_offers': [0, 0, 0, 0],
            'group_purch': [0, 0, 0, 0],
            'inspected': [0, 0, 0],
            'app_rate': 0.25,
            'last_contacts': 0,
            'last_promo': 0,
            'last_eligible': 0,
        })
    _STATE.clear()
    _STATE.update(st)


def _grade_mix(row):
    a, b, c = row['inspected']
    tot = a + b + c
    if tot >= 8:
        return [a / tot, b / tot, c / tot]
    return [0.30, 0.50, 0.20]


def _estimate_yield_and_intercept(pairs):
    # OLS estimate contacts = intercept + yield * promo_positions.
    n = len(pairs)
    if n < 3:
        return 1.0, 0.0
    xs = [float(p[0]) for p in pairs]
    ys = [float(p[1]) for p in pairs]
    xm = sum(xs) / n
    ym = sum(ys) / n
    den = sum((x - xm) * (x - xm) for x in xs)
    if den < 1e-9:
        # No observed variation. Use a neutral conservative yield.
        return 1.0, max(0.0, ym - xm)
    num = sum((xs[j] - xm) * (ys[j] - ym) for j in range(n))
    slope = num / den
    intercept = ym - slope * xm
    slope = _clamp(slope, 0.15, 5.0)
    if intercept < 0.0:
        intercept = 0.0
    if intercept > max(ys) + 20.0:
        intercept = max(ys)
    return slope, intercept


def _make_price_table(w_row, peer_row, row_st, factor, base_fee):
    # factor is expected gross resale / reference wholesale.
    # Returns [base_C, A_add, B_add] or None.
    bids = []
    caps = []
    prem = row_st['premium']
    margin_rate = row_st['margin']
    for g in range(3):
        w = max(0.0, _as_float(w_row[g] if g < len(w_row) else 0.0))
        net = w * factor * 0.985
        risk = max(3.0, 0.004 * w)
        cap = net - float(base_fee) - risk - margin_rate * w
        caps.append(cap)
        pb = max(0.0, _as_float(peer_row[g] if g < len(peer_row) else 0.0))
        if pb > 0.0:
            ref = pb * (1.0 + prem) + 1.0
        else:
            ref = max(1.0, cap * 0.5)
        bid = min(cap, ref)
        bid = int(math.floor(bid))
        if bid < 0:
            bid = 0
        bids.append(bid)
    capA = int(math.floor(caps[0]))
    capB = int(math.floor(caps[1]))
    capC = int(math.floor(caps[2]))
    # base price is paid for grade C, but A and B must never be below it.
    base = min(bids[2], capA, capB, capC)
    if base < 1:
        return None
    pA = max(base, min(bids[0], capA))
    pB = max(base, min(bids[1], capB))
    pA = min(pA, MAXV)
    pB = min(pB, MAXV)
    base = min(base, MAXV)
    return [int(base), int(pA - base), int(pB - base)]


def _table_abs_prices(tbl):
    if tbl is None:
        return [0, 0, 0]
    b, a, c = tbl
    return [b + a, b + c, b]


def _action_get_instr(action, row):
    if not isinstance(action, dict):
        return {}
    v = action.get(KEYS[row])
    return v if isinstance(v, dict) else {}


def _table_present(tbl):
    if not isinstance(tbl, (list, tuple)) or len(tbl) != 3:
        return False
    try:
        vals = [_as_int(tbl[j]) for j in range(3)]
    except Exception:
        return False
    return not (vals[0] == 0 and vals[1] == 0 and vals[2] == 0)


def _num_array_days():
    return None


def _avg_w_for_model_grade(st, model, grade, day_lo, day_hi):
    vals = []
    for (d, w) in st.get('w_hist', []):
        if day_lo <= d <= day_hi:
            try:
                vals.append(float(w[model][grade]))
            except Exception:
                pass
    if vals:
        return sum(vals) / len(vals)
    # nearest available observation
    best = None
    best_dist = 10 ** 9
    for (d, w) in st.get('w_hist', []):
        try:
            v = float(w[model][grade])
        except Exception:
            continue
        dist = min(abs(d - day_lo), abs(d - day_hi))
        if dist < best_dist:
            best_dist = dist
            best = v
    return best if best is not None else 0.0


def _row_mix(st, row):
    ins = st['rows'][row]['inspected']
    tot = ins[0] + ins[1] + ins[2]
    if tot >= 8:
        return [ins[0] / tot, ins[1] / tot, ins[2] / tot]
    return [0.30, 0.50, 0.20]


def _lot_ref_per_unit(st, orig_day, row, inspected_counts):
    model = ROW_MODEL[row]
    tot = inspected_counts[0] + inspected_counts[1] + inspected_counts[2]
    if tot > 0:
        mix = [inspected_counts[g] / tot for g in range(3)]
    else:
        mix = _row_mix(st, row)
    hi = min(st.get('last_round_seen', orig_day + 6), orig_day + 6)
    lo = orig_day + 1
    if hi < lo:
        hi = lo
    ref = 0.0
    for g in range(3):
        ref += mix[g] * _avg_w_for_model_grade(st, model, g, lo, hi)
    return ref, mix


def _process_receipt(obs):
    st = _STATE
    receipt = obs.get('receipt') or {}
    if not isinstance(receipt, dict) or not receipt:
        return
    day = _as_int(receipt.get('day'), 0)
    if day <= 0 or day == st.get('last_receipt_day'):
        return
    st['last_receipt_day'] = day
    prev_obs = st.get('prev_obs') or {}
    prev_receipt = prev_obs.get('receipt') if isinstance(prev_obs, dict) else None
    last_action = st.get('last_action') or {}

    panel = receipt.get('panel') or []
    flow = receipt.get('flow') or []
    lots = receipt.get('lots') or []

    # Group report and contactability aggregates, per row.
    for i in range(6):
        row = st['rows'][i]
        p = _safe_list(panel[i] if i < len(panel) else [], 15, 0)
        positions = max(0, p[0])
        contacts = max(0, p[1])
        agreed = max(0, p[2])
        reports = max(0, p[3])
        first_apps = max(0, p[4])
        accepted = max(0, p[11])
        rejected_limit = max(0, p[12])
        rejected_slots = max(0, p[13])
        rejected_cash = max(0, p[14])
        total_apps = max(first_apps, accepted + rejected_limit + rejected_slots + rejected_cash)

        # Promotion contact response history.
        row['last_contacts'] = contacts
        row['last_promo'] = positions
        row['contacts_total'] += contacts
        if positions > 0 or contacts > 0:
            row['contacts_hist'].append((positions, contacts))
            if len(row['contacts_hist']) > 40:
                row['contacts_hist'] = row['contacts_hist'][-40:]

        if contacts > 0:
            ratio = _clamp(agreed / contacts, 0.0, 1.0)
            if row.get('check_agree_ewma') is None:
                row['check_agree_ewma'] = ratio
            else:
                row['check_agree_ewma'] = 0.75 * row['check_agree_ewma'] + 0.25 * ratio

        rep_counts = [max(0, p[5]), max(0, p[6]), max(0, p[7])]
        cont_counts = [max(0, p[8]), max(0, p[9]), max(0, p[10])]
        for g in range(3):
            row['rep_counts'][g] += rep_counts[g]
            row['cont_counts'][g] += cont_counts[g]
            st['rep_counts'][g] += rep_counts[g]
            st['cont_counts'][g] += cont_counts[g]

        # Grade mix and purchase outcomes.
        f = _safe_list(flow[i] if i < len(flow) else [], 13, 0)
        for g in range(3):
            row['inspected'][g] += max(0, f[g])
        row['purchases_total'] += max(0, f[5])
        row['returned_total'] = row.get('returned_total', 0) + max(0, f[4])
        row['accepted_total'] = row.get('accepted_total', 0) + accepted

        # Estimate how many leads were actually offered a quote yesterday.
        direct_instr = _action_get_instr(last_action, i)
        direct_offered = 0
        if _table_present(direct_instr.get('direct')):
            direct_offered = max(0, contacts - reports)
        group_offers = st.get('last_group_offers') or [[0, 0, 0, 0] for _ in range(6)]
        go = group_offers[i] if i < len(group_offers) else [0, 0, 0, 0]
        total_offers = direct_offered + sum(max(0, _as_int(x)) for x in go[1:4])
        row['offers_total'] = row.get('offers_total', 0) + total_offers
        row['apps_total'] = row.get('apps_total', 0) + total_apps
        if total_offers > 0:
            cap_ratio = _clamp(total_apps / float(total_offers), 0.0, 1.5)
            if row.get('capture_ewma') is None:
                row['capture_ewma'] = cap_ratio
            else:
                row['capture_ewma'] = 0.70 * row['capture_ewma'] + 0.30 * cap_ratio
        row['last_accepted'] = accepted
        row['last_rejected_limit'] = rejected_limit
        row['last_rejected_slots'] = rejected_slots
        row['last_rejected_cash'] = rejected_cash

    # Group-specific resale realization from lots.
    for lot in lots:
        if not isinstance(lot, (list, tuple)) or len(lot) < 16:
            continue
        orig_day = _as_int(lot[0], day)
        row_idx = _clamp(_as_int(lot[1], 0), 0, 5)
        group = _clamp(_as_int(lot[2], 0), 0, 3)
        lf = _safe_list(lot[3:16], 13, 0)
        sold = max(0, lf[8])
        gross = max(0.0, _as_float(lf[9]))
        if sold <= 0 or gross <= 0.0:
            continue
        inspected_counts = [max(0, lf[0]), max(0, lf[1]), max(0, lf[2])]
        ref_unit, _mix = _lot_ref_per_unit(st, orig_day, row_idx, inspected_counts)
        if ref_unit <= 0.0:
            continue
        ref_total = sold * ref_unit
        ratio = _clamp(gross / ref_total, 0.45, 1.35)
        st['group_obs_units'][group] += sold
        st['group_obs_ratio_sum'][group] += ratio * sold
        prior_n = 60.0
        prior_v = GROUP_PRIOR_FACTOR[group]
        obs_n = st['group_obs_units'][group]
        obs_v = st['group_obs_ratio_sum'][group]
        if obs_n > 0:
            st['group_factor'][group] = _clamp((obs_v + prior_v * prior_n) / (obs_n + prior_n), 0.68, 1.10)
        st['group_extra']['extra'] += max(0, lf[10])
        st['group_extra']['closing'] += max(0, lf[11])
        st['group_extra']['sold'] += sold

    # If there were aggregate row sales but no lots, use a gentle aggregate fallback.
    if not lots:
        for i in range(6):
            f = _safe_list(flow[i] if i < len(flow) else [], 13, 0)
            sold = max(0, f[8])
            gross = max(0.0, _as_float(f[9]))
            if sold <= 0 or gross <= 0.0:
                continue
            cur_round = st.get('last_round_seen', day)
            ref_unit, _mix = _lot_ref_per_unit(st, max(0, cur_round - 4), i,
                                               [max(0, f[0]), max(0, f[1]), max(0, f[2])])
            if ref_unit > 0.0:
                ratio = _clamp(gross / (sold * ref_unit), 0.50, 1.30)
                alpha = _clamp(sold / (sold + 80.0), 0.02, 0.15)
                st['group_factor'][0] = _clamp(st['group_factor'][0] * (1 - alpha) + ratio * alpha,
                                               0.62, 1.12)


def _report_shares(st, row):
    # Return estimated (clear, review, missing) shares of completed reports.
    row = st['rows'][row]
    rc = row.get('rep_counts', [0, 0, 0])
    tot = rc[0] + rc[1] + rc[2]
    if tot >= 20:
        return [rc[g] / tot for g in range(3)]
    gc = st.get('rep_counts', [0, 0, 0])
    gt = gc[0] + gc[1] + gc[2]
    prior = [0.55, 0.28, 0.17]
    if gt + 20 <= 0:
        return prior
    vals = []
    for g in range(3):
        vals.append((rc[g] + prior[g] * 20.0) / (tot + 20.0))
    return vals


def _contactable_fractions(st, row):
    row = st['rows'][row]
    out = []
    prior = [0.70, 0.55, 0.35]
    for g in range(3):
        cnt = row.get('rep_counts', [0, 0, 0])[g]
        con = row.get('cont_counts', [0, 0, 0])[g]
        out.append((con + prior[g] * 8.0) / (cnt + 8.0))
    return out


def _check_agree_prob(st, row):
    row = st['rows'][row]
    v = row.get('check_agree_ewma')
    if v is None:
        return 0.55
    return _clamp(v, 0.05, 1.0)


GROUP_PRIOR_FACTOR = [0.935, 0.980, 0.860, 0.920]
GROUP_PRIOR_CONV = [0.160, 0.450, 0.280, 0.180]
GROUP_PRIOR_MIX = [
    [0.30, 0.50, 0.20],
    [0.42, 0.42, 0.16],
    [0.18, 0.45, 0.37],
    [0.25, 0.45, 0.30],
]
REPORT_SHARES_PRIOR = [0.55, 0.28, 0.17]
SURVIVAL_PRIOR = [0.70, 0.55, 0.35]
CONV_PRIOR_OFFERS = 25.0


def _ensure_state():
    st = _STATE
    if not st:
        _init_state()
        st = _STATE
    st.setdefault('round_seen', 0)
    st.setdefault('last_round_seen', 0)
    st.setdefault('last_action', None)
    st.setdefault('prev_obs', None)
    st.setdefault('last_receipt_day', None)
    st.setdefault('last_extra_day', None)
    st.setdefault('w_hist', [])
    st.setdefault('group_factor', list(GROUP_PRIOR_FACTOR))
    if 'group_factor' not in st or len(st['group_factor']) != 4:
        st['group_factor'] = list(GROUP_PRIOR_FACTOR)
    st.setdefault('group_obs_units', [0, 0, 0, 0])
    st.setdefault('group_obs_ratio_sum', [0.0, 0.0, 0.0, 0.0])
    st.setdefault('group_extra', {'extra': 0, 'closing': 0, 'sold': 0})
    st.setdefault('rep_counts', [0, 0, 0])
    st.setdefault('cont_counts', [0, 0, 0])
    st.setdefault('last_group_offers', [[0, 0, 0, 0] for _ in range(6)])
    st.setdefault('last_direct_quoted', [False] * 6)
    st.setdefault('last_requested_positions', [0] * 6)
    st.setdefault('promo_fill_ewma', 1.0)
    st.setdefault('check_explore_days', 4)
    rows = st.get('rows')
    if not isinstance(rows, list) or len(rows) != 6:
        # Rebuild row records while preserving whatever top-level state exists.
        rows = []
        for _i in range(6):
            rows.append({
                'premium': 0.003,
                'margin': 0.004,
                'contacts_hist': [],
            })
        st['rows'] = rows
    for row in rows:
        row.setdefault('premium', 0.003)
        row.setdefault('margin', 0.004)
        row.setdefault('margin_rate', 0.035)
        row.setdefault('risk_rate', 0.012)
        row.setdefault('contacts_hist', [])
        row.setdefault('contacts_total', 0)
        row.setdefault('purchases_total', 0)
        row.setdefault('returned_total', 0)
        row.setdefault('apps_total', 0)
        row.setdefault('offers_total', 0)
        row.setdefault('accepted_total', 0)
        row.setdefault('inspected', [0, 0, 0])
        row.setdefault('group_inspected', [[0, 0, 0] for _ in range(4)])
        row.setdefault('direct_offers', 0)
        row.setdefault('direct_purch', 0)
        row.setdefault('direct_inspected', 0)
        row.setdefault('group_offers', [0, 0, 0, 0])
        row.setdefault('group_purch', [0, 0, 0, 0])
        row.setdefault('rep_counts', [0, 0, 0])
        row.setdefault('cont_counts', [0, 0, 0])
        row.setdefault('check_agree_ewma', None)
        row.setdefault('capture_ewma', None)
        row.setdefault('promo_requested_total', 0)
        row.setdefault('promo_actual_total', 0)
        row.setdefault('last_contacts', 0)
        row.setdefault('last_promo', 0)
        row.setdefault('last_accepted', 0)
        row.setdefault('last_rejected_limit', 0)
        row.setdefault('last_rejected_slots', 0)
        row.setdefault('last_rejected_cash', 0)
        row.setdefault('last_apps', 0)
        row.setdefault('last_cap_limited', False)
        if not isinstance(row.get('group_inspected'), list) or len(row['group_inspected']) != 4:
            row['group_inspected'] = [[0, 0, 0] for _ in range(4)]
        if not isinstance(row.get('group_offers'), list) or len(row['group_offers']) != 4:
            row['group_offers'] = [0, 0, 0, 0]
        if not isinstance(row.get('group_purch'), list) or len(row['group_purch']) != 4:
            row['group_purch'] = [0, 0, 0, 0]
        if not isinstance(row.get('rep_counts'), list) or len(row['rep_counts']) != 3:
            row['rep_counts'] = [0, 0, 0]
        if not isinstance(row.get('cont_counts'), list) or len(row['cont_counts']) != 3:
            row['cont_counts'] = [0, 0, 0]


def _build_price_table(w_row, peer_row, factor, base_fee, premium, risk_rate=0.004):
    # Build [base_C, A_add, B_add]. Every absolute price is at or below its
    # own expected-profit ceiling, and A/B are never priced below C.
    bids = []
    caps = []
    for g in range(3):
        w = max(0.0, _as_float(w_row[g] if g < len(w_row) else 0.0))
        if w <= 0.0:
            caps.append(0.0)
            bids.append(0)
            continue
        net = w * factor * 0.985
        risk = max(2.5, risk_rate * w)
        cap = net - float(base_fee) - risk - 0.005 * w
        if cap < 0.0:
            cap = 0.0
        caps.append(cap)
        pb = max(0.0, _as_float(peer_row[g] if g < len(peer_row) else 0.0))
        if pb > 0.0:
            ref = pb * (1.0 + premium) + 1.0
        else:
            ref = cap
        bid = min(cap, ref)
        bid = int(math.floor(bid + 1e-9))
        if bid < 0:
            bid = 0
        bids.append(bid)
    # The table's minimum payout is the price paid for grade C. Make C the
    # minimum absolute bid so all add-ons are nonnegative.
    base = min(bids)
    if base <= 0:
        # If C cannot be bought profitably, still allow A/B bids only if
        # those absolute bids are positive and the resulting table is valid.
        base = 0
        pA = min(bids[0], int(math.floor(caps[0] + 1e-9)))
        pB = min(bids[1], int(math.floor(caps[1] + 1e-9)))
        pA = max(0, pA)
        pB = max(0, pB)
        if pA == 0 and pB == 0:
            return None
        return [0, int(min(pA, MAXV)), int(min(pB, MAXV))]
    pA = min(bids[0], int(math.floor(caps[0] + 1e-9)))
    pB = min(bids[1], int(math.floor(caps[1] + 1e-9)))
    pA = max(base, pA)
    pB = max(base, pB)
    base = min(base, MAXV)
    return [int(base), int(min(MAXV, pA - base)), int(min(MAXV, pB - base))]


def _mix_for_group(st, row, group):
    rowst = st['rows'][row]
    cnt = rowst.get('group_inspected', [[0, 0, 0] for _ in range(4)])[group]
    tot = cnt[0] + cnt[1] + cnt[2]
    prior = GROUP_PRIOR_MIX[group]
    # Blend row/group data with the group prior. Direct observations also
    # inherit the overall row mix when available.
    if group == 0:
        rowcnt = rowst.get('inspected', [0, 0, 0])
        rtot = rowcnt[0] + rowcnt[1] + rowcnt[2]
        if rtot >= 8:
            prior = [rowcnt[0] / rtot, rowcnt[1] / rtot, rowcnt[2] / rtot]
    w = min(tot, 8)
    return [(cnt[k] + prior[k] * 8.0) / (tot + 8.0) for k in range(3)]


def _expected_margin_for_table(st, obs, row, group, table):
    if table is None:
        return 0.0
    model = ROW_MODEL[row]
    try:
        w = obs.get('wholesale', [[0, 0, 0], [0, 0, 0]])[model]
    except Exception:
        w = [0, 0, 0]
    abs_p = _table_abs_prices(table)
    mix = _mix_for_group(st, row, group)
    factor = st.get('group_factor', GROUP_PRIOR_FACTOR)[group]
    gross_net = 0.985 * factor * sum(mix[k] * _as_float(w[k] if k < len(w) else 0)
                                      for k in range(3))
    purchase = sum(mix[k] * _as_float(abs_p[k]) for k in range(3))
    return gross_net - purchase - BASE_FEE[row]


def _conversion_for_group(st, row, group):
    rowst = st['rows'][row]
    if group == 0:
        offers = rowst.get('direct_offers', 0)
        purch = rowst.get('direct_purch', 0)
    else:
        offers = rowst.get('group_offers', [0, 0, 0, 0])[group]
        purch = rowst.get('group_purch', [0, 0, 0, 0])[group]
    prior = GROUP_PRIOR_CONV[group]
    den = offers + CONV_PRIOR_OFFERS
    if den <= 0:
        return prior
    return _clamp((purch + prior * CONV_PRIOR_OFFERS) / den, 0.01, 0.95)


def _extra_receipt_learning(obs):
    st = _STATE
    receipt = obs.get('receipt') or {}
    if not isinstance(receipt, dict) or not receipt:
        return
    day = _as_int(receipt.get('day'), 0)
    if day <= 0 or st.get('last_extra_day') == day:
        return
    st['last_extra_day'] = day
    panel = receipt.get('panel') or []
    flow = receipt.get('flow') or []
    lots = receipt.get('lots') or []
    last_action = st.get('last_action') or {}
    last_direct = st.get('last_direct_quoted') or [False] * 6
    last_group = st.get('last_group_offers') or [[0, 0, 0, 0] for _ in range(6)]

    for i in range(6):
        rowst = st['rows'][i]
        p = _safe_list(panel[i] if i < len(panel) else [], 15, 0)
        contacts = max(0, p[1])
        reports = max(0, p[3])
        first_apps = max(0, p[4])
        instr = _action_get_instr(last_action, i)
        direct_quoted = bool(last_direct[i]) or _table_present(instr.get('direct'))
        if direct_quoted:
            rowst['direct_offers'] = rowst.get('direct_offers', 0) + max(0, contacts - reports)
        if i < len(last_group):
            go = last_group[i]
            for g in range(1, 4):
                if g < len(go):
                    rowst['group_offers'][g] = rowst.get('group_offers', [0, 0, 0, 0])[g] + max(0, _as_int(go[g]))
        rowst['last_apps'] = first_apps

        # Premium adaptation from observed application rate. Only adjust
        # after a reasonable number of offers, and only mildly.
        if rowst.get('offers_total', 0) >= 25 and rowst.get('capture_ewma') is not None:
            ar = _as_float(rowst['capture_ewma'])
            prem = _as_float(rowst.get('premium', 0.002))
            if ar < 0.10:
                prem += 0.0010
            elif ar > 0.45 and not rowst.get('last_cap_limited', False):
                prem -= 0.0005
            rowst['premium'] = _clamp(prem, 0.0005, 0.012)
            mr = _as_float(rowst.get('margin_rate', 0.035), 0.035)
            rr = _as_float(rowst.get('risk_rate', 0.012), 0.012)
            if ar < 0.10:
                mr -= 0.006
                rr -= 0.001
            elif ar < 0.18:
                mr -= 0.002
            elif ar > 0.45:
                mr += 0.005
                rr += 0.001
            elif ar > 0.32:
                mr += 0.002
            rowst['margin_rate'] = _clamp(mr, 0.010, 0.12)
            rowst['risk_rate'] = _clamp(rr, 0.004, 0.03)

    # Group-level purchases and inspected grade mix come from lot rows.
    any_lot = False
    for lot in lots:
        if not isinstance(lot, (list, tuple)) or len(lot) < 16:
            continue
        any_lot = True
        row_i = _clamp(_as_int(lot[1], 0), 0, 5)
        group = _clamp(_as_int(lot[2], 0), 0, 3)
        lf = _safe_list(lot[3:16], 13, 0)
        rowst = st['rows'][row_i]
        gi = rowst.get('group_inspected', [[0, 0, 0] for _ in range(4)])[group]
        for g in range(3):
            gi[g] = gi[g] + max(0, lf[g])
        if group == 0:
            rowst['direct_inspected'] = rowst.get('direct_inspected', 0) + sum(max(0, lf[g]) for g in range(3))
            rowst['direct_purch'] = rowst.get('direct_purch', 0) + max(0, lf[5])
        else:
            rowst['group_purch'][group] = rowst.get('group_purch', [0, 0, 0, 0])[group] + max(0, lf[5])

    if not any_lot:
        # Fallback for a simulator that omits lot rows: attribute row totals
        # to the direct group.
        for i in range(6):
            f = _safe_list(flow[i] if i < len(flow) else [], 13, 0)
            rowst = st['rows'][i]
            gi = rowst.get('group_inspected', [[0, 0, 0] for _ in range(4)])[0]
            for g in range(3):
                gi[g] = gi[g] + max(0, f[g])
            rowst['direct_inspected'] = rowst.get('direct_inspected', 0) + sum(max(0, f[g]) for g in range(3))
            rowst['direct_purch'] = rowst.get('direct_purch', 0) + max(0, f[5])

    # Update actual-vs-requested promotion fill ratio.
    req = st.get('last_requested_positions') or [0] * 6
    sum_req = sum(max(0, _as_int(x)) for x in req)
    if sum_req > 0:
        sum_act = 0
        for i in range(6):
            p = _safe_list(panel[i] if i < len(panel) else [], 15, 0)
            sum_act += max(0, p[0])
        ratio = _clamp(sum_act / float(sum_req), 0.0, 1.5)
        old = _as_float(st.get('promo_fill_ewma', 1.0), 1.0)
        st['promo_fill_ewma'] = _clamp(0.75 * old + 0.25 * ratio, 0.05, 1.5)

def _contact_params(st, row):
    pairs = st['rows'][row].get('contacts_hist', [])[-50:]
    n = len(pairs)
    if n >= 2:
        xs = [float(p[0]) for p in pairs]
        ys = [float(p[1]) for p in pairs]
        xm = sum(xs) / n
        ym = sum(ys) / n
        den = sum((x - xm) * (x - xm) for x in xs)
        if den > 1e-9:
            slope = sum((xs[j] - xm) * (ys[j] - ym) for j in range(n)) / den
            intercept = ym - slope * xm
        else:
            slope = 1.0
            intercept = max(0.0, ym - xm)
    elif n == 1:
        p = float(pairs[0][0])
        c = float(pairs[0][1])
        if p > 0.0:
            intercept = 0.25 * c
            slope = 0.75 * c / p
        else:
            intercept = c
            slope = 1.0
    else:
        intercept = 20.0
        slope = 1.0
    return _clamp(slope, 0.1, 5.0), _clamp(intercept, 0.0, 500.0)


def _forecast_contacts(st, row, positions):
    slope, intercept = _contact_params(st, row)
    bias = _as_float(st['rows'][row].get('contact_bias', 0.0), 0.0)
    return max(0.0, intercept + slope * _as_float(positions, 0.0) + bias)


def _make_table_for_group(obs, row, group, conv):
    st = _STATE
    model = ROW_MODEL[row]
    wrows = obs.get('wholesale') or [[0, 0, 0], [0, 0, 0]]
    wrow = wrows[model] if model < len(wrows) else [0, 0, 0]
    ch = (obs.get('channels') or {}).get(KEYS[row]) or {}
    peer = ch.get('peer_yuan') or [[0, 0, 0], [0, 0, 0]]
    p0 = _safe_list(peer[0] if len(peer) > 0 else [], 3, 0)
    p1 = _safe_list(peer[1] if len(peer) > 1 else [], 3, 0)
    peer_row = [max(p0[g], p1[g]) for g in range(3)]
    factor = st.get('group_factor', GROUP_PRIOR_FACTOR)[group]
    hfee = float(HANDOVER_FEE[row])
    prem = _as_float(st['rows'][row].get('premium', 0.003), 0.003)
    if group not in (0, 1):
        prem *= 0.5
    caps = []
    bids = []
    for g in range(3):
        w = max(0.0, _as_float(wrow[g] if g < len(wrow) else 0, 0.0))
        if w <= 0.0:
            caps.append(0.0)
            bids.append(0)
            continue
        target = max(5.0, 0.004 * w)
        fixed = (hfee + 15.0) + conv * 14.0 + (1.0 - conv) * 18.0 + target
        cap = 0.985 * factor * w - fixed / max(conv, 0.05)
        if cap < 0.0:
            cap = 0.0
        caps.append(cap)
        ref = peer_row[g] * (1.0 + prem) + 1.0 if peer_row[g] > 0 else cap
        bid = int(math.floor(min(cap, ref) + 1e-9))
        if bid < 0:
            bid = 0
        bids.append(bid)
    capA = int(math.floor(caps[0] + 1e-9))
    capB = int(math.floor(caps[1] + 1e-9))
    capC = int(math.floor(caps[2] + 1e-9))
    base = min(bids[2], capA, capB, capC)
    if base < 0:
        base = 0
    pA = max(base, min(bids[0], capA))
    pB = max(base, min(bids[1], capB))
    base = min(base, MAXV)
    pA = min(pA, MAXV)
    pB = min(pB, MAXV)
    if base == 0 and pA == 0 and pB == 0:
        return None
    return [int(base), int(pA - base), int(pB - base)]


def _expected_profit_per_inspected(obs, row, group, table, conv):
    st = _STATE
    model = ROW_MODEL[row]
    wrows = obs.get('wholesale') or [[0, 0, 0], [0, 0, 0]]
    wrow = wrows[model] if model < len(wrows) else [0, 0, 0]
    mix = _mix_for_group(st, row, group)
    factor = st.get('group_factor', GROUP_PRIOR_FACTOR)[group]
    abs_p = _table_abs_prices(table)
    net = 0.985 * factor * sum(mix[g] * _as_float(wrow[g] if g < len(wrow) else 0, 0.0) for g in range(3))
    purchase = sum(mix[g] * _as_float(abs_p[g], 0.0) for g in range(3))
    hfee = float(HANDOVER_FEE[row])
    return conv * (net - purchase) - (hfee + 15.0) - conv * 14.0 - (1.0 - conv) * 18.0


def _direct_conv(st, row):
    r = st['rows'][row]
    ins = sum(r.get('inspected', [0, 0, 0]))
    pur = r.get('purchases_total', 0)
    prior = [0.68, 0.68, 0.58, 0.58, 0.62, 0.62][row]
    if ins >= 20 and pur > 0:
        return _clamp(pur / float(ins), 0.25, 0.92)
    return prior


def _group_conv(st, row, group, cd):
    if group == 0:
        return cd
    r = st['rows'][row]
    gi = r.get('group_inspected', [[0, 0, 0] for _ in range(4)])[group]
    tot = sum(gi)
    gp = r.get('group_purch', [0, 0, 0, 0])[group]
    mult = [1.0, 1.12, 0.88, 0.95][group]
    prior = _clamp(cd * mult, 0.15, 0.92)
    if tot >= 12 and gp > 0:
        return _clamp((gp + prior * 12.0) / (tot + 12.0), 0.15, 0.95)
    return prior


def _weighted_survival(st, row):
    shares = _report_shares(st, row)
    fracs = _contactable_fractions(st, row)
    return _clamp(sum(shares[g] * fracs[g] for g in range(3)), 0.05, 0.95)


def _value_per_contact(obs):
    st = _STATE
    rec = obs.get('receipt') or {}
    spent = rec.get('spent_fen') or {} if isinstance(rec, dict) else {}
    remitted = _as_float(obs.get('remitted_fen'), 0.0) / 100.0
    receivable = _as_float(obs.get('receivable_fen'), 0.0) / 100.0
    bought = st.get('total_purchased', 0)
    bought_amt = st.get('total_purchase_amt', 0.0) / 100.0
    stock = sum(max(0, _as_int(x)) for x in _safe_list(obs.get('stock'), 6, 0))
    avg_price = bought_amt / max(1, bought)
    cogs = max(0.0, bought_amt - stock * avg_price)
    profit = remitted + receivable - cogs
    for key in ('intake', 'returned', 'shipping', 'promotion', 'checks'):
        profit -= _as_float(spent.get(key), 0.0) / 100.0
    contacts = st.get('total_contacts', 0)
    if contacts >= 50 and profit > 0.0:
        return _clamp(profit / float(contacts), 0.0, 500.0)
    vals = []
    for r in (obs.get('wholesale') or [[0, 0, 0], [0, 0, 0]])[:2]:
        for x in r:
            vals.append(_as_float(x, 0.0))
    avgw = sum(vals) / max(1, len(vals))
    return max(5.0, 0.003 * avgw)

def _max_slots_per_row(obs, row, day):
    # Conservative view of capacity. For mail (2-day earliest inspection),
    # today's booking cannot use tomorrow's slot, so reserve one day.
    slots = _safe_list(obs.get('inspection_slots'), 3, 0)
    if row >= 4:
        base = slots[1] if len(slots) > 1 else 0
        # Mail bookings spread across inspection days 2 and 3 (index 1 and 2).
        return max(0, base + (slots[2] if len(slots) > 2 else 0))
    return max(0, slots[0] if slots else 0)


def _round_tracking(obs):
    st = _STATE
    receipt = obs.get('receipt') or {}
    if isinstance(receipt, dict) and receipt and _as_int(receipt.get('day'), 0) > 0:
        rday = _as_int(receipt.get('day'), 0)
        if st.get('last_round_tracking_day') == rday:
            return
        st['last_round_tracking_day'] = rday
        flow = receipt.get('flow') or []
        panel = receipt.get('panel') or []
        for i in range(6):
            f = _safe_list(flow[i] if i < len(flow) else [], 13, 0)
            p = _safe_list(panel[i] if i < len(panel) else [], 15, 0)
            st['total_purchased'] = st.get('total_purchased', 0) + max(0, f[5])
            st['total_purchase_amt'] = st.get('total_purchase_amt', 0.0) + max(0.0, _as_float(f[6])) * 100.0
            st['total_contacts'] = st.get('total_contacts', 0) + max(0, p[1])


def _accrue_extras(obs):
    # The receipt spent_fen is cumulative. We only need cumulative flow values
    # for global accounting; _value_per_contact already reads remitted,
    # receivable and cumulative spent_fen.
    return


def decide(observation):
    obs = observation if isinstance(observation, dict) else {}
    _ensure_state()
    st = _STATE
    _process_receipt(obs)
    _extra_receipt_learning(obs)
    _round_tracking(obs)

    rnd = _as_int(obs.get('round'), 1)
    rounds = _as_int(obs.get('rounds'), 28)
    if rounds <= 0:
        rounds = 28
    st['round_seen'] = rnd
    st['last_round_seen'] = rnd
    st['last_action'] = None
    st['prev_obs'] = obs

    # Save wholesale history for later lot-reference matching.
    w = obs.get('wholesale') or [[0, 0, 0], [0, 0, 0]]
    try:
        wh = [[_as_float(w[m][g], 0.0) for g in range(3)] for m in range(2)]
        st.setdefault('w_hist', []).append((rnd, wh))
        if len(st['w_hist']) > 40:
            st['w_hist'] = st['w_hist'][-40:]
    except Exception:
        pass

    avail_yuan = max(0, _as_int(obs.get('available_yuan'), 0))
    avail_fen = avail_yuan * 100
    if avail_yuan < 1:
        st['last_group_offers'] = [[0, 0, 0, 0] for _ in range(6)]
        st['last_direct_quoted'] = [False] * 6
        st['last_requested_positions'] = [0] * 6
        return {}

    channels = obs.get('channels') or {}
    n_rounds_left = max(1, rounds - rnd + 1)
    last_round = rnd >= rounds
    vpc = _value_per_contact(obs)
    q_checks_base = 0.55 if rnd <= 4 else (0.35 if rnd <= 8 else 0.0)
    if last_round:
        q_checks_base = 0.0

    # Promotion total supply cap and value estimate.
    unit_costs = []
    for i in range(6):
        ch = channels.get(KEYS[i]) or {}
        unit_costs.append(max(0, _as_int(ch.get('contact_yuan'), 0)))
    pos_supply = []
    for i in range(6):
        ch = channels.get(KEYS[i]) or {}
        pos_supply.append(max(0, _as_int(ch.get('positions'), 0)))
    total_supply = sum(pos_supply)
    fill = _clamp(_as_float(st.get('promo_fill_ewma', 1.0), 1.0), 0.1, 1.2)

    # Per-row expected economics and promotion value.
    row_plans = []
    for i in range(6):
        cd = _direct_conv(st, i)
        direct_tbl = _make_table_for_group(obs, i, 0, cd)
        group_tbls = [None, None, None, None]
        group_tbls[0] = direct_tbl
        for g in (1, 2, 3):
            cg = _group_conv(st, i, g, cd)
            group_tbls[g] = _make_table_for_group(obs, i, g, cg)
        surv = _weighted_survival(st, i)
        # Check share affects whether direct leads are actually quoted.
        shares = _report_shares(st, i)
        fracs = _contactable_fractions(st, i)
        group_tbls_for_report = [None, group_tbls[1], group_tbls[2], group_tbls[3]]
        v_per_contact_row = 0.0
        # Direct-only path profit and group path profit, per new contact.
        # Direct path: every non-report contact can become an application.
        if direct_tbl is not None:
            prof = _expected_profit_per_inspected(obs, i, 0, direct_tbl, cd)
            v_per_contact_row = max(v_per_contact_row, max(0.0, prof) * cd * 0.85)
        # Group path: contacts -> reports -> survive -> contactable -> offer.
        surv_after_contact = _weighted_survival(st, i)
        prior = [0.0, 0.0, 0.0, 0.0]
        for g in range(3):
            idx = g + 1
            tbl = group_tbls[idx]
            if tbl is None:
                continue
            cg = _group_conv(st, i, idx, cd)
            prof = _expected_profit_per_inspected(obs, i, idx, tbl, cg)
            # Weight: report share * contactable fraction * conversion.
            wgt = shares[g] * fracs[g] * cg
            prior[idx] = max(0.0, prof) * wgt
        v_per_contact_row += sum(prior) * 0.55
        row_plans.append({
            'cd': cd,
            'direct': direct_tbl,
            'groups': group_tbls,
            'surv': surv,
            'vpc': max(0.0, v_per_contact_row),
            'shares': shares,
            'fracs': fracs,
        })

    avg_vpc = max(1.0, sum(max(0.0, rp['vpc']) for rp in row_plans) / 6.0)
    promo_value = max(0.25 * vpc, avg_vpc)
    promo_value = _clamp(promo_value, 0.5, 5000.0)

    # First pass: how much promotion is worth requesting, limited by supply.
    desired_pos = [0] * 6
    for i in range(6):
        unit = unit_costs[i]
        if unit <= 0 or pos_supply[i] <= 0:
            desired_pos[i] = 0
            continue
        # Contacts from promotions only are slope*positions. Use the slope
        # from history, and a conservative default when no history exists.
        slope, intercept = _contact_params(st, i)
        slope = max(0.25, slope * 0.95)
        row_val = max(0.0, row_plans[i]['vpc'])
        gain_per_pos = max(0.0, slope) * row_val - unit
        # Exploration is cheap and essential: sample a few positions early
        # whenever at least one quote table exists, even if our rough prior
        # says the margin is thin.
        has_any_table = any(t is not None for t in row_plans[i]['groups']) or row_plans[i]['direct'] is not None
        explore_cap = [0, 4, 4, 6, 8, 10, 12, 14][min(7, rnd)] if has_any_table else 0
        if gain_per_pos > 0.0:
            cap = pos_supply[i]
            if rnd <= 3:
                cap = min(cap, 8)
            elif rnd <= 7:
                cap = min(cap, 20)
            elif rnd <= 14:
                cap = min(cap, 45)
            else:
                cap = min(cap, 70)
            desired_pos[i] = cap
        else:
            desired_pos[i] = min(pos_supply[i], explore_cap)

    # Budget cap for promotions and checks.
    check_cost_reserve = int(min(600, max(0, sum(pos_supply))) * 0.0)  # placeholder
    # We will allocate checks after choosing promotion; initial budget must
    # leave room for requested checks, so first compute tentative checks and
    # promotion under a 10% cash cushion.
    def allocate_with_cap(budget_total, checks_total):
        nonlocal desired_pos
        # Ad-hoc scaled promotion when over budget.
        cost = sum(desired_pos[i] * unit_costs[i] for i in range(6))
        target_promo = budget_total - checks_total * 9
        if target_promo < 0:
            target_promo = 0
        if cost > target_promo and cost > 0:
            ratio = target_promo / float(cost)
            newp = []
            for i in range(6):
                newp.append(int(math.floor(desired_pos[i] * ratio)))
            desired_pos = newp
            cost = sum(desired_pos[i] * unit_costs[i] for i in range(6))
        return max(0, cost)

    # Promotion budget is constrained by current cash; leave a small
    # operational cushion for checks and immediate cash needs.
    promo_budget_cap = int(avail_yuan * 0.90)
    # Initial checks: allocate based on headroom over promotion cost.
    promo_cost_est = sum(desired_pos[i] * unit_costs[i] for i in range(6))
    headroom = max(0, avail_yuan - promo_cost_est)
    max_checks_affordable = min(600, int(headroom / 9))
    if last_round:
        max_checks_affordable = 0

    checks_alloc = [0] * 6
    if max_checks_affordable > 0 and q_checks_base > 0.0:
        # Allocate checks only to rows that (a) have enough contacts and
        # (b) have positive expected group-path value; prioritize high margin.
        weights = []
        for i in range(6):
            rp = row_plans[i]
            # Expected new contacts without promotion, plus promotion-driven.
            slope, intercept = _contact_params(st, i)
            c_est = intercept + slope * desired_pos[i]
            # Estimate how many are eligible: contacts who would not get
            # a direct quote because they are taken for pre-check.
            elig = c_est * 0.75
            group_val = 0.0
            shares, fracs = rp['shares'], rp['fracs']
            for g in range(3):
                tbl = rp['groups'][g + 1]
                if tbl is not None:
                    cg = _group_conv(st, i, g + 1, rp['cd'])
                    prof = _expected_profit_per_inspected(obs, i, g + 1, tbl, cg)
                    group_val += shares[g] * fracs[g] * cg * prof
            direct_val = 0.0
            if rp['direct'] is not None:
                direct_val = max(0.0, _expected_profit_per_inspected(obs, i, 0, rp['direct'], rp['cd'])) * rp['cd']
            net = max(0.0, group_val - direct_val)
            weights.append((max(0.0, net), max(1.0, elig)))
        # Allocate proportionally to weight. Small integer counts, then
        # distribute leftovers by expected gain.
        scores = []
        for i in range(6):
            wgt, elig = weights[i]
            if wgt > 0 and elig >= 1.0 and q_checks_base > 0:
                scores.append((wgt * min(elig, 120.0), i))
        scores.sort(reverse=True)
        remaining = max_checks_affordable
        allocs = [0] * 6
        total_score = sum(max(1e-9, x[0]) for x in scores)
        if total_score > 0:
            for sc, i in scores:
                n_est = int(round(remaining * sc / total_score))
                allocs[i] = max(0, n_est)
        # Clamp to actual eligible estimate per row.
        for i in range(6):
            slope, intercept = _contact_params(st, i)
            c_est = intercept + slope * desired_pos[i]
            allocs[i] = min(allocs[i], max(0, int(math.ceil(c_est * 1.2))))
        total = sum(allocs)
        if total > remaining and total > 0:
            ratio = remaining / float(total)
            allocs = [int(math.floor(a * ratio)) for a in allocs]
        checks_alloc = allocs

    # Recalculate total budget compliance.
    def total_pretrade_cost():
        return sum(desired_pos[i] * unit_costs[i] for i in range(6)) + sum(checks_alloc) * 9

    # If total exceeds 94% of available, scale down promotion, then checks.
    cap_total = int(avail_yuan * 0.94)
    for _ in range(4):
        tc = total_pretrade_cost()
        if tc <= cap_total:
            break
        # Cut promotion first.
        pcost = sum(desired_pos[i] * unit_costs[i] for i in range(6))
        excess = tc - cap_total
        if pcost > 0:
            ratio = max(0.0, (pcost - excess) / float(pcost))
            desired_pos = [int(math.floor(p * ratio)) for p in desired_pos]
            tc = total_pretrade_cost()
            if tc <= cap_total:
                break
        else:
            break
        # Then reduce checks.
        excess = tc - cap_total
        need_cut = int(math.ceil(excess / 9.0))
        while need_cut > 0 and sum(checks_alloc) > 0:
            # cut from row with largest allocation
            idx = max(range(6), key=lambda j: checks_alloc[j])
            take = min(checks_alloc[idx], max(1, need_cut))
            checks_alloc[idx] -= take
            need_cut -= take
    # Re-cap promotions one final time to be absolutely certain.
    while sum(desired_pos[i] * unit_costs[i] for i in range(6)) + sum(checks_alloc) * 9 > avail_yuan and any(desired_pos):
        # Reduce most expensive / lowest-value promotion row first.
        idx = max(range(6), key=lambda j: unit_costs[j] if desired_pos[j] > 0 else -1)
        desired_pos[idx] = max(0, desired_pos[idx] - 1)
    while sum(desired_pos[i] * unit_costs[i] for i in range(6)) + sum(checks_alloc) * 9 > avail_yuan and any(checks_alloc):
        idx = max(range(6), key=lambda j: checks_alloc[j])
        checks_alloc[idx] -= 1

    # Estimate reservation cash requirements for appointments. Each accepted
    # appointment freezes its maximum payment, handover, inspection, and 18
    # follow-up. It is better to stay comfortably within cash after costs.
    pretrade_cost = sum(desired_pos[i] * unit_costs[i] for i in range(6)) + sum(checks_alloc) * 9
    cash_left = max(0, avail_yuan - pretrade_cost)
    # Use 92% of remaining cash for appointment authorization to keep buffer.
    cash_for_appts = int(cash_left * 0.92)

    # Estimate incoming applications per row and allocate appointment limits.
    est_apps = [0.0] * 6
    eligible_contacts = [0.0] * 6
    for i in range(6):
        slope, intercept = _contact_params(st, i)
        c_est = intercept + slope * desired_pos[i]
        # Approximate the conversion from contact to application.
        cd = row_plans[i]['cd']
        # Reports crowd out direct quotes; estimate report count share.
        frac_checked = 0.0
        # Check share of new contacts is limited by actual checks per row.
        if c_est > 0:
            frac_checked = min(0.9, checks_alloc[i] / max(1.0, c_est))
        direct_contacts = c_est * (1.0 - frac_checked)
        surv = _weighted_survival(st, i)
        group_contacts = c_est * frac_checked * surv
        # Use capture EWMA to predict applications per offered contact.
        ar = _as_float(st['rows'][i].get('capture_ewma'), 0.0)
        if ar <= 0.0:
            ar = 0.25 if rnd <= 3 else 0.15
        ar = _clamp(ar, 0.02, 0.60)
        # Direct and group quote tables compete; use the weighted conversion.
        est_apps[i] = c_est * (1.0 - frac_checked) * ar + group_contacts * ar * 1.2
        # Also add tomorrow's report-based applications from yesterday's checks.
        receipt = obs.get('receipt') or {}
        if isinstance(receipt, dict) and receipt:
            p = _safe_list((receipt.get('panel') or [[] for _ in range(6)])[i]
                           if i < len(receipt.get('panel') or []) else [], 15, 0)
            est_apps[i] += 0.0
        eligible_contacts[i] = c_est

    # Build per-row price tables. For report groups, only quote if we actually
    # expect contactable reports from yesterday.
    receipt = obs.get('receipt') or {}
    panel_prev = receipt.get('panel') if isinstance(receipt, dict) else None
    group_avail = [[0, 0, 0, 0] for _ in range(6)]
    if isinstance(panel_prev, list):
        for i in range(6):
            p = _safe_list(panel_prev[i] if i < len(panel_prev) else [], 15, 0)
            group_avail[i] = [0, max(0, p[8]), max(0, p[9]), max(0, p[10])]

    # First-choice application propensity declines as premium rises; group
    # quotes are somewhat more attractive than the direct quote.
    premium_level = [st['rows'][i].get('premium', 0.003) for i in range(6)]
    app_per_contact = [0.0] * 6
    for i in range(6):
        base = 0.25 if rnd <= 3 else 0.15
        pen = 0.0
        if premium_level[i] > 0.004:
            pen = min(0.12, (premium_level[i] - 0.004) * 15.0)
        app_per_contact[i] = _clamp(base * (1.0 - pen), 0.03, 0.45)
        # Blend with observed capture rate.
        ar = st['rows'][i].get('capture_ewma')
        if ar is not None:
            app_per_contact[i] = _clamp(0.55 * app_per_contact[i] + 0.45 * _as_float(ar, 0.15), 0.02, 0.5)

    # Quota: share available cash across rows in proportion to expected
    # contribution and urgency, with a floor/ceiling.
    row_score = [0.0] * 6
    for i in range(6):
        slope, intercept = _contact_params(st, i)
        c_est = intercept + slope * desired_pos[i]
        a_est = max(0.0, est_apps[i])
        rp = row_plans[i]
        prof = 0.0
        if rp['direct'] is not None:
            prof = max(0.0, _expected_profit_per_inspected(obs, i, 0, rp['direct'], rp['cd']))
        row_score[i] = max(1e-6, (1.0 + prof) * (a_est + 0.3 * c_est))

    # Application acceptance simulation to set limits and authorize cash.
    def avg_freeze_for_row(i):
        rp = row_plans[i]
        total_w = 0.0
        total_v = 0.0
        # Weighted by likely report group shares and contactability.
        if rp['direct'] is not None:
            wgt = max(0.05, 1.0 - sum(rp['shares']))
            abs_p = _table_abs_prices(rp['direct'])
            total_w += wgt
            total_v += wgt * (max(abs_p) + HANDOVER_FEE[i] + 15 + 18)
        for g in range(3):
            tbl = rp['groups'][g + 1]
            if tbl is None:
                continue
            wgt = rp['shares'][g] * rp['fracs'][g]
            if wgt <= 0:
                continue
            abs_p = _table_abs_prices(tbl)
            total_w += wgt
            total_v += wgt * (max(abs_p) + HANDOVER_FEE[i] + 15 + 18)
        if total_w <= 0:
            return 0.0
        return total_v / total_w

    # For each row, number of incoming applications for which we can authorize.
    max_affordable_apps = []
    for i in range(6):
        af = avg_freeze_for_row(i)
        if af <= 0.0:
            max_affordable_apps.append(0)
        else:
            max_affordable_apps.append(int(math.floor(cash_for_appts / af)))

    # Cash priority is by registration order across the six rows. Use marginal
    # expected profit per yuan of frozen cash as a rough ranking, but keep the
    # appointment limits separate and let rows compete for cash.
    cash_limit = [0] * 6
    remaining_cash = float(cash_for_appts)
    # Determine each row's demand/cap.
    row_demand = []
    for i in range(6):
        da = max(0.0, est_apps[i]) * 1.25 + 0.5
        # Also account for report-group offers if yesterday's reports exist.
        extra = 0.0
        for g in (1, 2, 3):
            if row_plans[i]['groups'][g] is not None:
                extra += group_avail[i][g] * row_plans[i]['fracs'][g - 1] * 0.75
        da += extra
        row_demand.append(max(0.0, da))
    # Order for cash allocation: high value density first, but subject to
    # the fact that each row's accepted applications consume cash. This only
    # sets limits; the simulator still processes in registration order.
    order = list(range(6))
    for i in order:
        af = avg_freeze_for_row(i)
        if af <= 0.0:
            cash_limit[i] = 0
            continue
        # We need to reserve cash for earlier ordered rows (by registration
        # order) - but the simulator handles the actual order. Set per-row
        # limits so the sum of expected accepted freezes stays under cash.
        # Conservative: each row's limit is min(demand, cash_affordable) and
        # then we scale all limits to fit total cash.
        cash_limit[i] = min(int(row_demand[i] + 0.999), max_affordable_apps[i], 80)
    total_expected_cost = sum(cash_limit[i] * avg_freeze_for_row(i) for i in range(6))
    if total_expected_cost > cash_for_appts and total_expected_cost > 0:
        ratio = cash_for_appts / total_expected_cost
        for i in range(6):
            cash_limit[i] = int(math.floor(cash_limit[i] * ratio))
    # Set appointment limits to a multiple of expected applications to avoid
    # quota rejections when the leading flow is larger than forecasted.
    limits = [0] * 6
    for i in range(6):
        base = max(1, int(math.ceil(est_apps[i] * 1.6))) if est_apps[i] > 0 else 1
        # If a prior run hit the row limit, expand modestly to avoid repeat.
        if st['rows'][i].get('last_rejected_limit', 0) > 0:
            base = max(base, int(math.ceil(st['rows'][i].get('last_accepted', 0) * 1.15)) + 2)
        # If slots are scarce, limits don't matter much but cap to slot count +
        # expected mail spread; slot rejections are handled by the simulator.
        cap_slots = _max_slots_per_row(obs, i, rnd)
        if cap_slots > 0:
            base = min(base, cap_slots + 10)
        limits[i] = _clamp(int(base), 1, 200)

    # Cash limits are converted to expected accepted counts; if cash is short,
    # lower the appointment limit as well to avoid rejecting the whole tail.
    for i in range(6):
        if cash_limit[i] <= 0:
            if row_plans[i]['direct'] is None and not any(t is not None for t in row_plans[i]['groups']):
                limits[i] = 0
            elif cash_for_appts > 2000:
                # Even when our forecast says zero, allow a few organic leads.
                limits[i] = 2
        else:
            limits[i] = min(limits[i], max(1, cash_limit[i] + 4))

    # Assemble the action.
    action = {}
    st['last_group_offers'] = [[0, 0, 0, 0] for _ in range(6)]
    st['last_direct_quoted'] = [False] * 6
    st['last_requested_positions'] = list(desired_pos)
    for i in range(6):
        instr = {}
        if desired_pos[i] > 0:
            instr['budget'] = int(desired_pos[i] * unit_costs[i])
        if checks_alloc[i] > 0 and not last_round:
            instr['checks'] = int(checks_alloc[i])
        if limits[i] > 0:
            instr['limit'] = int(limits[i])
        rp = row_plans[i]
        # Direct table: quote only if it can support at least some profit or
        # there are no report-based alternatives.
        dt = rp['direct']
        if dt is not None:
            # Avoid quoting if expected margin is negative.
            em = _expected_profit_per_inspected(obs, i, 0, dt, rp['cd'])
            if em > -1.0:
                instr['direct'] = dt
                st['last_direct_quoted'][i] = True
        # Report-based tables. Use them only if yesterday produced contactable
        # reports in that group, or if the group has strong prior value and
        # the day is still early. Explicit null otherwise.
        for g, key in ((1, 'clear'), (2, 'review'), (3, 'missing')):
            tbl = rp['groups'][g]
            has_leads = group_avail[i][g] > 0
            if tbl is not None and (has_leads or (rnd <= 6 and g == 1)):
                # For groups other than clear, require positive expected margin.
                cg = _group_conv(st, i, g, rp['cd'])
                em = _expected_profit_per_inspected(obs, i, g, tbl, cg)
                if em > -0.5:
                    instr[key] = tbl
                    st['last_group_offers'][i][g] = group_avail[i][g]
                else:
                    instr[key] = None
            else:
                instr[key] = None
        # Carry direct automatically for groups when direct was not quoted.
        if 'direct' not in instr:
            if any(k in instr and instr[k] is not None for k in ('clear', 'review', 'missing')):
                pass
            else:
                instr['direct'] = None
        action[KEYS[i]] = instr
    st['last_action'] = action
    return action

# ---- Revised decision layer -------------------------------------------------

GROUP_PRIOR_FACTOR = [0.935, 0.980, 0.860, 0.920]


def _make_table_v2(obs, row, group, conv):
    st = _STATE
    model = ROW_MODEL[row]
    wrows = obs.get('wholesale') or [[0, 0, 0], [0, 0, 0]]
    wrow = wrows[model] if model < len(wrows) else [0, 0, 0]
    ch = (obs.get('channels') or {}).get(KEYS[row]) or {}
    peer = ch.get('peer_yuan') or [[0, 0, 0], [0, 0, 0]]
    p0 = _safe_list(peer[0] if len(peer) > 0 else [], 3, 0)
    p1 = _safe_list(peer[1] if len(peer) > 1 else [], 3, 0)
    peer_best = [max(p0[g], p1[g]) for g in range(3)]
    factor = st.get('group_factor', GROUP_PRIOR_FACTOR)[group]
    hfee = float(HANDOVER_FEE[row])
    cv = max(0.10, float(conv))
    rowst = st['rows'][row]
    margin_rate = _clamp(_as_float(rowst.get('margin_rate', 0.035), 0.035), 0.010, 0.12)
    risk_rate = _clamp(_as_float(rowst.get('risk_rate', 0.012), 0.012), 0.004, 0.03)
    fixed = hfee + 15.0 + cv * 14.0 + (1.0 - cv) * 18.0
    bids = []
    caps = []
    for g in range(3):
        w = max(0.0, _as_float(wrow[g] if g < len(wrow) else 0.0, 0.0))
        if w <= 0.0:
            caps.append(0.0)
            bids.append(0)
            continue
        net = 0.985 * factor * w
        # Required buffer: operating margin plus uncertainty about the
        # actual auction realization relative to the reference price.
        target = max(8.0, margin_rate * w)
        risk = max(2.0, risk_rate * w)
        cap = net - (fixed + target) / cv - risk
        if cap < 0.0:
            cap = 0.0
        caps.append(cap)
        peer_b = float(peer_best[g])
        ref = peer_b * 1.006 + 1.0 if peer_b > 0.0 else cap
        bid = int(math.floor(min(cap, ref) + 1e-9))
        bids.append(max(0, bid))
    base = min(bids[0], bids[1], bids[2])
    if base <= 0:
        return None
    pA = min(max(base, bids[0]), int(math.floor(caps[0] + 1e-9)))
    pB = min(max(base, bids[1]), int(math.floor(caps[1] + 1e-9)))
    pA = min(MAXV, max(base, pA))
    pB = min(MAXV, max(base, pB))
    base = min(MAXV, base)
    return [int(base), int(pA - base), int(pB - base)]


def _observed_app_rate(st, row):
    r = st['rows'][row]
    v = r.get('capture_ewma')
    if v is None:
        return 0.18
    offers = max(0, _as_int(r.get('offers_total'), 0))
    if offers < 8:
        prior = 0.18
        return _clamp((_as_float(v, 0.18) * offers + prior * 30.0) / (offers + 30.0), 0.02, 0.65)
    return _clamp(_as_float(v, 0.18), 0.02, 0.65)


def _best_table_profit(obs, row, tbl, conv):
    if tbl is None or len(tbl) != 3 or tbl[0] <= 0:
        return -1e9
    return _expected_profit_per_inspected(obs, row, 0, tbl, conv)


def _new_decide(observation):
    global GROUP_PRIOR_FACTOR
    obs = observation if isinstance(observation, dict) else {}
    _ensure_state()
    st = _STATE
    _process_receipt(obs)
    _extra_receipt_learning(obs)
    _round_tracking(obs)

    rnd = _as_int(obs.get('round'), 1)
    rounds = _as_int(obs.get('rounds'), 28)
    if rounds <= 0:
        rounds = 28
    st['round_seen'] = rnd
    st['last_round_seen'] = rnd
    st['prev_obs'] = obs
    st['last_action'] = None

    # Save wholesale history for matching future resale receipts.
    try:
        w = obs.get('wholesale') or [[0, 0, 0], [0, 0, 0]]
        wh = [[_as_float(w[m][g], 0.0) for g in range(3)] for m in range(2)]
        st.setdefault('w_hist', []).append((rnd, wh))
        if len(st['w_hist']) > 40:
            st['w_hist'] = st['w_hist'][-40:]
    except Exception:
        pass

    avail = max(0, _as_int(obs.get('available_yuan'), 0))
    last_round = rnd >= rounds
    if avail < 1:
        st['last_group_offers'] = [[0, 0, 0, 0] for _ in range(6)]
        st['last_direct_quoted'] = [False] * 6
        st['last_requested_positions'] = [0] * 6
        st['last_action'] = {}
        return {}

    channels = obs.get('channels') or {}
    unit_cost = [max(0, _as_int((channels.get(KEYS[i]) or {}).get('contact_yuan'), 0)) for i in range(6)]
    pos_supply = [max(0, _as_int((channels.get(KEYS[i]) or {}).get('positions'), 0)) for i in range(6)]

    # Report lead groups available today, from yesterday's receipt.
    receipt = obs.get('receipt') or {}
    panel_prev = receipt.get('panel') if isinstance(receipt, dict) else None
    group_avail = [[0, 0, 0, 0] for _ in range(6)]
    if isinstance(panel_prev, list):
        for i in range(6):
            p = _safe_list(panel_prev[i] if i < len(panel_prev) else [], 15, 0)
            group_avail[i] = [0, max(0, p[8]), max(0, p[9]), max(0, p[10])]

    app_rate = [_observed_app_rate(st, i) for i in range(6)]
    plans = []
    for i in range(6):
        cd = _direct_conv(st, i)
        em0 = -1e9
        direct_tbl = _make_table_v2(obs, i, 0, cd)
        if direct_tbl is not None:
            em0 = _expected_profit_per_inspected(obs, i, 0, direct_tbl, cd)
        direct_ok = direct_tbl is not None and em0 > 0.25

        g_tbls = [None, None, None, None]
        g_ok = [False, False, False, False]
        g_em = [0.0, 0.0, 0.0, 0.0]
        g_conv = [cd, cd, cd, cd]
        for g in (1, 2, 3):
            cg = _group_conv(st, i, g, cd)
            g_conv[g] = cg
            tbl = _make_table_v2(obs, i, g, cg)
            if tbl is not None:
                em = _expected_profit_per_inspected(obs, i, g, tbl, cg)
                if em > 0.25:
                    g_tbls[g] = tbl
                    g_ok[g] = True
                    g_em[g] = em

        shares = _report_shares(st, i)
        fracs = _contactable_fractions(st, i)
        g_mult = [1.0, 1.15, 0.90, 0.95]
        direct_val = (max(0.0, em0) * app_rate[i]) if direct_ok else 0.0
        report_val = 0.0
        for g in (1, 2, 3):
            if g_ok[g]:
                ga = _clamp(app_rate[i] * g_mult[g], 0.03, 0.70)
                report_val += shares[g - 1] * fracs[g - 1] * ga * max(0.0, g_em[g])
        check_net = report_val - direct_val - 9.0
        best_val = max(direct_val, report_val - 9.0) if check_net > 0.5 else direct_val
        has_table = direct_ok or any(g_ok[1:])
        plans.append({
            'cd': cd, 'em0': em0, 'direct_tbl': direct_tbl, 'direct_ok': direct_ok,
            'g_tbls': g_tbls, 'g_ok': g_ok, 'g_em': g_em, 'g_conv': g_conv,
            'shares': shares, 'fracs': fracs, 'direct_val': direct_val,
            'report_val': report_val, 'check_net': check_net,
            'best_val': best_val, 'has_table': has_table,
        })

    # --- Promotion demand -------------------------------------------------
    desired_pos = [0] * 6
    slopes = [1.0] * 6
    intercepts = [0.0] * 6
    for i in range(6):
        slope, intercept = _contact_params(st, i)
        slopes[i] = max(0.20, slope)
        intercepts[i] = max(0.0, intercept)
        pl = plans[i]
        if not pl['has_table'] or pos_supply[i] <= 0:
            desired_pos[i] = 0
            continue
        unit = unit_cost[i]
        best = max(0.0, pl['best_val'])
        # One additional promotion position buys a few more contacts; each
        # contact converts to an application/inspection at app_rate[i].
        # best_val already includes that conversion factor, so multiply by
        # the contact yield only. Keep a floor so early noise does not kill
        # profitable customer acquisition.
        marginal = slopes[i] * best
        if rnd <= 3:
            prog_cap = 12
        elif rnd <= 7:
            prog_cap = 30
        elif rnd <= 14:
            prog_cap = 60
        else:
            prog_cap = 110
        if unit <= 0:
            desired_pos[i] = min(pos_supply[i], max(prog_cap, 40))
        elif marginal > unit * 1.02:
            desired_pos[i] = min(pos_supply[i], prog_cap * 2)
        else:
            # Keep buying a modest block throughout the selling season:
            # even marginal-looking promotion builds the pipeline that feeds
            # future precheck reports and higher-grade sales.
            base_cap = max(3, min(prog_cap, 4 + rnd * 2))
            desired_pos[i] = min(pos_supply[i], base_cap)

    # --- Precheck allocation ----------------------------------------------
    checks_alloc = [0] * 6
    if not last_round:
        frac_cap = 0.25 if rnd <= 2 else (0.40 if rnd <= 4 else (0.55 if rnd <= 8 else 0.70))
        wants = [0] * 6
        weights = [0.0] * 6
        for i in range(6):
            pl = plans[i]
            if pl['check_net'] <= 0.5:
                continue
            c_est = intercepts[i] + slopes[i] * desired_pos[i]
            if c_est < 1.0:
                continue
            fcap = 1.0 if not pl['direct_ok'] else frac_cap
            w = int(math.floor(c_est * fcap))
            if w < 1 and c_est >= 1.0 and pl['check_net'] > 2.0:
                w = 1
            wants[i] = max(0, w)
            weights[i] = pl['check_net'] * max(1, w)
        total_want = sum(wants)
        if total_want > 600:
            order = sorted(range(6), key=lambda j: weights[j], reverse=True)
            remaining = 600
            for i in order:
                if remaining <= 0:
                    break
                take = min(wants[i], remaining)
                checks_alloc[i] = take
                remaining -= take
        else:
            checks_alloc = wants
    else:
        checks_alloc = [0] * 6

    # --- Slot capacity cap on promotion ----------------------------------
    try:
        slots = _safe_list(obs.get('inspection_slots'), 3, 0)
        total_slots = max(0, slots[0]) + max(0, slots[1]) + max(0, slots[2])
    except Exception:
        total_slots = 0
    if total_slots > 0:
        organic_apps = 0.0
        inc_apps = 0.0
        for i in range(6):
            ar = app_rate[i]
            organic_apps += intercepts[i] * ar
            inc_apps += slopes[i] * desired_pos[i] * ar
        capacity = max(0.0, total_slots * 1.15 - organic_apps)
        if inc_apps > capacity and inc_apps > 1e-9:
            ratio = max(0.0, capacity / inc_apps)
            for i in range(6):
                desired_pos[i] = int(math.floor(desired_pos[i] * ratio))

    # --- Budget cap for promotion + checks -------------------------------
    spend_cap = min(avail, max(0, int(avail * 0.35)))
    check_cost = sum(checks_alloc) * 9
    if check_cost > spend_cap:
        # Preserve checks first, then scale promotion.
        remaining = max(0, spend_cap - check_cost)
    else:
        remaining = spend_cap - check_cost
    promo_cost = sum(desired_pos[i] * unit_cost[i] for i in range(6))
    if promo_cost > remaining and promo_cost > 0:
        ratio = max(0.0, remaining / float(promo_cost))
        for i in range(6):
            desired_pos[i] = int(math.floor(desired_pos[i] * ratio))
    # Final hard validation guarantee.
    while sum(desired_pos[i] * unit_cost[i] for i in range(6)) + sum(checks_alloc) * 9 > avail:
        if any(desired_pos):
            idx = max(range(6), key=lambda j: unit_cost[j] if desired_pos[j] > 0 else -1)
            desired_pos[idx] = max(0, desired_pos[idx] - 1)
        elif any(checks_alloc):
            idx = max(range(6), key=lambda j: checks_alloc[j])
            checks_alloc[idx] -= 1
        else:
            break

    # --- Appointment limits for scarce inspection capacity ----------------
    try:
        slots_now = _safe_list(obs.get('inspection_slots'), 3, 0)
        total_slots_now = max(0, slots_now[0]) + max(0, slots_now[1]) + max(0, slots_now[2])
    except Exception:
        total_slots_now = 0

    exp_apps = [0.0] * 6
    for i in range(6):
        pl = plans[i]
        c_est = max(0.0, intercepts[i] + slopes[i] * desired_pos[i])
        frac_checked = 0.0
        if c_est > 0.0:
            frac_checked = _clamp(checks_alloc[i] / c_est, 0.0, 0.9)
        if pl['direct_ok']:
            exp_apps[i] += c_est * (1.0 - frac_checked) * app_rate[i]
        for g in (1, 2, 3):
            if pl['g_ok'][g] and group_avail[i][g] > 0:
                gm = [1.0, 1.15, 0.90, 0.95][g]
                ga = _clamp(app_rate[i] * gm, 0.03, 0.70)
                exp_apps[i] += group_avail[i][g] * ga

    appt_limits = [None] * 6
    total_exp_apps = sum(exp_apps)
    if total_slots_now > 0 and total_exp_apps > 1.0:
        capacity = max(1, int(math.floor(total_slots_now * 1.20)))
        nat = [0] * 6
        for i in range(6):
            if plans[i]['has_table']:
                nat[i] = max(1, int(math.ceil(exp_apps[i] * 1.7)) + 1) if exp_apps[i] > 0.2 else 2
        if sum(nat) > capacity:
            prio = [0.0] * 6
            for i in range(6):
                pl = plans[i]
                em = -1e9
                if pl['direct_ok']:
                    em = max(em, pl['em0'])
                for g in (1, 2, 3):
                    if pl['g_ok'][g]:
                        em = max(em, pl['g_em'][g])
                prio[i] = max(0.0, em)
            order = sorted(range(6), key=lambda j: (prio[j], exp_apps[j]), reverse=True)
            remaining = capacity
            alloc = [0] * 6
            for i in order:
                if remaining <= 0:
                    break
                take = min(nat[i], remaining)
                alloc[i] = take
                remaining -= take
            appt_limits = alloc
        # If capacity is ample, omit limits so organic demand is not capped.

# --- Assemble action --------------------------------------------------
    action = {}
    st['last_group_offers'] = [[0, 0, 0, 0] for _ in range(6)]
    st['last_direct_quoted'] = [False] * 6
    st['last_requested_positions'] = list(desired_pos)
    for i in range(6):
        pl = plans[i]
        instr = {}
        budget = int(desired_pos[i] * unit_cost[i])
        if budget > 0:
            instr['budget'] = budget
        if checks_alloc[i] > 0 and not last_round:
            instr['checks'] = int(checks_alloc[i])
        if appt_limits[i] is not None and appt_limits[i] > 0:
            instr['limit'] = int(appt_limits[i])

        direct_active = bool(pl['direct_ok'])
        group_active = [False, False, False]
        for g in (1, 2, 3):
            if pl['g_ok'][g] and group_avail[i][g] > 0:
                group_active[g - 1] = True
        if direct_active or any(group_active) or pl['direct_tbl'] is not None or any(pl['g_ok'][1:]):
            instr['direct'] = pl['direct_tbl'] if direct_active else None
            for g, key in ((1, 'clear'), (2, 'review'), (3, 'missing')):
                if group_active[g - 1]:
                    instr[key] = pl['g_tbls'][g]
                    st['last_group_offers'][i][g] = group_avail[i][g]
                else:
                    instr[key] = None
        if direct_active:
            st['last_direct_quoted'][i] = True

        if instr:
            action[KEYS[i]] = instr
        else:
            action[KEYS[i]] = {}

    st['last_action'] = action
    return action


decide = _new_decide

# Use a realistic initial contacts-per-position prior so early promotion
# spending is not abandoned before enough yield data accumulates.
def _contact_params(st, row):
    pairs = st['rows'][row].get('contacts_hist', [])[-50:]
    n = len(pairs)
    prior_slope = 4.0
    prior_intercept = 20.0
    if n >= 2:
        xs = [float(p[0]) for p in pairs]
        ys = [float(p[1]) for p in pairs]
        xm = sum(xs) / n
        ym = sum(ys) / n
        den = sum((x - xm) * (x - xm) for x in xs)
        if den > 1e-9:
            slope = sum((xs[j] - xm) * (ys[j] - ym) for j in range(n)) / den
            intercept = ym - slope * xm
        else:
            slope = prior_slope
            intercept = max(0.0, ym - slope * xm)
        # Blend a small sample with the prior to avoid lock-in to an unlucky
        # first day of low position counts.
        if n < 5:
            wt = n / 5.0
            slope = wt * slope + (1.0 - wt) * prior_slope
            intercept = wt * intercept + (1.0 - wt) * prior_intercept
    elif n == 1:
        pc = float(pairs[0][0])
        cc = float(pairs[0][1])
        if pc > 0.0:
            slope = 0.35 * (cc / pc) + 0.65 * prior_slope
            intercept = 0.5 * max(0.0, cc - slope * pc) + 0.5 * prior_intercept
        else:
            slope = prior_slope
            intercept = cc
    else:
        slope = prior_slope
        intercept = prior_intercept
    return _clamp(slope, 0.25, 6.0), _clamp(intercept, 0.0, 500.0)
