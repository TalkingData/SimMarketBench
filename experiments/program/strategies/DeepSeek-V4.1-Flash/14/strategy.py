# -*- coding: utf-8 -*-
# Weekly recall strategy. Standard-library only; decide(observation) -> Action.
import math

_STATE = {}

FALLBACK_RET = 0.010
FALLBACK_ANY = 0.014
FALLBACK_LISTEN = 0.08
SEND_THRESHOLD = 0.16
DISCOUNT_THRESHOLD = 0.24


def _bucket_recent(n):
    if n <= 0:
        return 0
    if n == 1:
        return 1
    return 2


def _bucket_gap(g):
    if g <= 3:
        return 0
    if g <= 7:
        return 1
    return 2


def _bucket_orders(n):
    if n <= 0:
        return 0
    if n == 1:
        return 1
    return 2


def _bucket_epgap(g):
    if g <= 0:
        return 0
    if g <= 2:
        return 1
    return 2


def _expired_state(end_week, week, ever_ordered):
    if not ever_ordered or end_week <= -90:
        return 0
    d = week - end_week
    if d <= 4:
        return 1
    if d <= 8:
        return 2
    return 3


def _pack_features(work, state, recent, gap, orders, epgap, upd, rival, prevmsg):
    k = int(work) & 1
    k |= (int(state) & 3) << 1
    k |= (int(recent) & 3) << 3
    k |= (int(gap) & 3) << 5
    k |= (int(orders) & 3) << 7
    k |= (int(epgap) & 3) << 9
    k |= (int(upd) & 1) << 11
    k |= (int(rival) & 1) << 12
    k |= (int(prevmsg) & 3) << 13
    return k


def _level_keys(k):
    return (k & 31, k & 2047, k & 8191, k)


def _add_counts(table, keys, msg, any_order, retained_order, listened):
    arr = table.get(msg)
    if arr is None:
        arr = ({}, {}, {}, {})
        table[msg] = arr
    broad, mid, wide, full = keys
    for lvl, key in enumerate((broad, mid, wide, full)):
        d = arr[lvl]
        c = d.get(key)
        if c is None:
            c = [0, 0, 0, 0]
            d[key] = c
        c[0] += 1
        c[1] += int(any_order)
        c[2] += int(retained_order)
        c[3] += int(listened)
    g = _STATE.get('global_counts')
    if g is not None:
        c = g.get(msg)
        if c is None:
            c = [0, 0, 0, 0]
            g[msg] = c
        c[0] += 1
        c[1] += int(any_order)
        c[2] += int(retained_order)
        c[3] += int(listened)


def _global_rate(msg, field, prior, strength=30.0):
    g = _STATE.get('global_counts', {}).get(msg)
    if not g or g[0] <= 0:
        return prior
    return (g[field] + strength * prior) / (g[0] + strength)


def _query_rate(table, msg, keys, field, prior, alphas=(24.0, 12.0, 6.0, 3.0)):
    p = _global_rate(msg, field, prior)
    arr = table.get(msg)
    if arr is None:
        return p
    for lvl in range(4):
        c = arr[lvl].get(keys[lvl])
        if c is None or c[0] <= 0:
            continue
        a = alphas[lvl]
        p = (c[field] + a * p) / (c[0] + a)
    return max(0.0, min(1.0, p))


def _init_state(obs):
    listeners = obs.get('listeners', []) or []
    work_by_id = {}
    for row in listeners:
        try:
            work_by_id[int(row[0])] = int(row[1])
        except Exception:
            pass

    cal = {}
    for row in obs.get('past_calendar', []) or []:
        try:
            w = int(row[0])
            cal[w] = [int(row[1]), int(row[2]), int(row[3]), int(row[4])]
        except Exception:
            pass

    weeks = sorted(cal.keys())
    updates = {}
    for w in weeks:
        if (w - 1) in cal:
            updates[w] = [1 if cal[w][0] > cal[w - 1][0] else 0,
                          1 if cal[w][1] > cal[w - 1][1] else 0]
        else:
            updates[w] = [0, 0]

    hist = {}
    for row in obs.get('history', []) or []:
        try:
            i, w, heard, msg, paid, refund, revoke = [int(x) for x in row]
        except Exception:
            continue
        d = hist.get(i)
        if d is None:
            d = {}
            hist[i] = d
        d[w] = (heard, msg, paid, refund, revoke)

    table = {0: ({}, {}, {}, {}), 1: ({}, {}, {}, {}), 2: ({}, {}, {}, {})}
    info = {}
    order_listens = []
    discount_values = []

    _STATE.clear()
    _STATE.update({
        'table': table,
        'global_counts': {0: [0, 0, 0, 0], 1: [0, 0, 0, 0], 2: [0, 0, 0, 0]},
        'info': info,
        'cal': cal,
        'updates_hist': updates,
        'prev_keys': {},
        'prev_actions': {},
        'processed_week': 0,
        'avg_order_listens': 2.0,
        'd_hist': 0,
    })

    for i, work in work_by_id.items():
        d = {
            'work': work,
            'listen_weeks': [],
            'ever_ordered': False,
            'end_week': -99,
            'retained': 0,
            'refunds': 0,
            'revokes': 0,
            'orders': [],
        }
        h = hist.get(i, {})
        last_listen = -99
        seen_listen = set()

        for w in range(-15, 1):
            ev = h.get(w)
            if ev is None:
                heard = msg = paid = refund = revoke = 0
            else:
                heard, msg, paid, refund, revoke = ev

            active = d['end_week'] >= w
            gap = w - last_listen if last_listen > -90 else 99
            recent8 = 0
            for lw in seen_listen:
                if w - 8 <= lw < w:
                    recent8 += 1

            # training example for an actual handover-period message
            if msg > 0 and w >= -14 and (not active) and gap >= 2:
                state = _expired_state(d['end_week'], w, d['ever_ordered'])
                epgap = _bucket_epgap(w - d['end_week'] if d['ever_ordered'] else 99)
                k = _pack_features(work, state, _bucket_recent(recent8),
                                   _bucket_gap(gap), _bucket_orders(d['retained']),
                                   epgap, updates.get(w, [0, 0])[work],
                                   cal.get(w, [0, 0, 0, 0])[2 + work], 0)
                _add_counts(table, _level_keys(k), msg,
                            1 if paid > 0 else 0,
                            1 if paid > 0 and not refund else 0,
                            1 if heard > 0 else 0)

            # natural no-message observation: useful for baseline (especially
            # because natural listening/order rates differ strongly by segment)
            if msg == 0 and w >= -14 and (not active) and gap >= 2:
                state = _expired_state(d['end_week'], w, d['ever_ordered'])
                epgap = _bucket_epgap(w - d['end_week'] if d['ever_ordered'] else 99)
                k = _pack_features(work, state, _bucket_recent(recent8),
                                   _bucket_gap(gap), _bucket_orders(d['retained']),
                                   epgap, updates.get(w, [0, 0])[work],
                                   cal.get(w, [0, 0, 0, 0])[2 + work], 0)
                _add_counts(table, _level_keys(k), 0,
                            1 if paid > 0 else 0,
                            1 if paid > 0 and not refund else 0,
                            1 if heard > 0 else 0)

            if heard > 0 and w not in seen_listen:
                seen_listen.add(w)
                d['listen_weeks'].append(w)
                last_listen = w
            if paid > 0:
                d['orders'].append((w, paid, refund))
                d['ever_ordered'] = True
                if refund:
                    d['refunds'] += 1
                else:
                    d['retained'] += 1
                    d['end_week'] = max(d['end_week'], w + 3)
                if msg == 2 and 0 <= 29 - paid <= 28:
                    discount_values.append(29 - paid)
            if revoke:
                d['revokes'] += 1

        d['listen_weeks'].sort()
        info[i] = d

    # average listens in the four weeks after an observed retained order
    for d in info.values():
        lw = d['listen_weeks']
        for w, paid, refund in d['orders']:
            if paid > 0 and not refund:
                cnt = 0
                for x in lw:
                    if w <= x <= w + 3:
                        cnt += 1
                order_listens.append(cnt)
    if order_listens:
        avg = sum(order_listens) / float(len(order_listens))
        _STATE['avg_order_listens'] = max(1.0, min(4.0, avg))

    if discount_values:
        discount_values.sort()
        _STATE['d_hist'] = max(0, min(28, int(round(discount_values[len(discount_values)//2]))))


def _consume_events(obs):
    r = int(obs.get('round', 1))
    prev = r - 1
    if prev < 1 or _STATE.get('processed_week') == prev:
        return
    info = _STATE['info']
    table = _STATE['table']
    prev_keys = _STATE.get('prev_keys', {})
    for row in obs.get('events', []) or []:
        try:
            i = int(row[0]); sent = int(row[1]); release = int(row[2])
            trial = int(row[3]); disc = int(row[4]); listened = int(row[5])
            prog = int(row[6]); paid = int(row[7]); refund = int(row[8]); revoke = int(row[9])
        except Exception:
            continue
        d = info.get(i)
        if d is None:
            continue
        if listened:
            if not d['listen_weeks'] or d['listen_weeks'][-1] != prev:
                d['listen_weeks'].append(prev)
                d['listen_weeks'].sort()
        if paid > 0:
            d['ever_ordered'] = True
            d['orders'].append((prev, paid, refund))
            if refund:
                d['refunds'] += 1
            else:
                d['retained'] += 1
                d['end_week'] = max(d['end_week'], prev + 3)
        if revoke:
            d['revokes'] += 1
        if sent and i in prev_keys:
            keys = _level_keys(prev_keys[i])
            msg_type = 2 if disc > 0 else 1
            _add_counts(table, keys, msg_type,
                        1 if paid > 0 else 0,
                        1 if paid > 0 and not refund else 0,
                        1 if listened else 0)
    _STATE['processed_week'] = prev


def _query_rates(keys):
    table = _STATE['table']
    p0_ret = _query_rate(table, 0, keys, 2, FALLBACK_RET)
    p0_any = _query_rate(table, 0, keys, 1, max(FALLBACK_ANY, p0_ret))
    p1_ret = _query_rate(table, 1, keys, 2, p0_ret)
    p1_any = _query_rate(table, 1, keys, 1, max(p0_any, p1_ret))
    p2_ret_hist = _query_rate(table, 2, keys, 2, p1_ret)
    p2_any_hist = _query_rate(table, 2, keys, 1, max(p1_any, p2_ret_hist))
    # Guarantee monotonic any-order rates.
    p0_any = max(p0_any, p0_ret)
    p1_any = max(p1_any, p1_ret)
    p2_any_hist = max(p2_any_hist, p2_ret_hist)
    return p0_ret, p0_any, p1_ret, p1_any, p2_ret_hist, p2_any_hist


def _discount_rate(p1, p2_hist, d, d_hist):
    if d <= 0:
        return p1
    if p2_hist <= p1:
        return p1
    if d_hist <= 0:
        d_hist = 8
    ratio = float(d) / float(d_hist)
    if ratio <= 1.0:
        # Increasing discount within the historically observed range.
        scale = math.sqrt(max(0.0, ratio))
    else:
        scale = 1.0 + 0.35 * math.log(ratio)
    scale = max(0.0, min(1.55, scale))
    return min(0.95, p1 + (p2_hist - p1) * scale)


def _discount_candidates():
    d_hist = int(_STATE.get('d_hist', 0))
    vals = {0, 2, 5, 8, 10, 12, 15, 18, 22}
    if d_hist > 0:
        vals.add(max(0, min(28, d_hist)))
        vals.add(max(0, min(28, 2 * d_hist)))
    return sorted(vals)


def _choose_theme(work, progress, latest, updates):
    if updates[work] and progress < latest[work]:
        return 'release'
    return 'continue'


def _current_recent_count(info, week, last):
    cnt = 0
    lo = week - 8
    for w in info.get('listen_weeks', []):
        if w >= lo:
            cnt += 1
    if last >= lo:
        cnt = max(cnt, 1)
    return cnt


def _select(obs):
    r = int(obs.get('round', 1))
    updates = [1 if x else 0 for x in obs.get('updates', [0, 0])]
    rivals = [1 if x else 0 for x in obs.get('rival_releases', [0, 0])]
    latest = [int(x) for x in obs.get('latest', [1, 1])]
    info_map = _STATE['info']
    avg_listens = float(_STATE.get('avg_order_listens', 2.0))
    d_hist = int(_STATE.get('d_hist', 0))
    discounts = _discount_candidates()

    selected = {}
    keys_by_id = {}

    for row in obs.get('listeners', []) or []:
        try:
            i = int(row[0]); work = int(row[1]); last = int(row[2])
            progress = int(row[3]); valid_to = int(row[4])
            auth = int(row[5]); contactable = int(row[6])
        except Exception:
            continue
        if contactable != 1 or auth != 1:
            continue
        if valid_to >= r:
            continue
        d = info_map.get(i)
        if d is None:
            continue
        gap = r - last
        if gap < 2:
            continue

        state = _expired_state(valid_to, r, bool(d.get('ever_ordered')))
        if state < 0:
            continue
        epgap = 99
        if d.get('ever_ordered'):
            epgap = r - int(valid_to)
        recent8 = _current_recent_count(d, r, last)
        k = _pack_features(work, state, _bucket_recent(recent8),
                           _bucket_gap(gap), _bucket_orders(d.get('retained', 0)),
                           _bucket_epgap(epgap), updates[work], rivals[work], 0)
        keys = _level_keys(k)
        p0r, p0a, p1r, p1a, p2rh, p2ah = _query_rates(keys)

        best_ev = -1e9
        best_d = None
        # Regular message (d=0).
        ev0 = (p1r - p0r) * 29.0 * 0.96 - (p1a - p0a) * avg_listens * 0.45 - 0.38
        if ev0 > best_ev:
            best_ev = ev0
            best_d = 0

        for disc in discounts:
            if disc <= 0:
                continue
            p2r = _discount_rate(p1r, p2rh, disc, d_hist)
            p2a = _discount_rate(p1a, p2ah, disc, d_hist)
            inc_rev = (p2r * (29.0 - disc) - p0r * 29.0) * 0.96
            inc_roy = (p2a - p0a) * avg_listens * 0.45
            ev = inc_rev - inc_roy - 0.38
            if ev > best_ev:
                best_ev = ev
                best_d = disc

        threshold = 0.02 if best_d == 0 else 0.05
        if best_d is None or best_ev <= threshold:
            continue
        theme = _choose_theme(work, progress, latest, updates)
        selected[i] = (theme, False, int(best_d))
        keys_by_id[i] = k

    return selected, keys_by_id


def _action_from_selected(selected):
    groups = {}
    for i, (theme, trial, disc) in selected.items():
        key = (theme, bool(trial), int(disc))
        arr = groups.get(key)
        if arr is None:
            arr = []
            groups[key] = arr
        arr.append(int(i))
    batches = []
    seen = set()
    for key in sorted(groups.keys(), key=lambda x: (x[2], x[1], x[0])):
        theme, trial, disc = key
        ids = []
        for i in sorted(groups[key]):
            if i in seen or i < 1 or i > 10000:
                continue
            seen.add(i)
            ids.append(i)
        if not ids:
            continue
        batch = {'ids': ids}
        if theme and theme != 'continue':
            batch['message'] = theme
        if trial:
            batch['trial'] = True
        if disc > 0:
            batch['discount_yuan'] = int(disc)
        batches.append(batch)
    return {'batches': batches}


def decide(observation):
    try:
        _ensure_state(observation)
        _consume_events(observation)
        selected, keys = _select(observation)
        action = _action_from_selected(selected)
        _STATE['prev_actions'] = selected
        _STATE['prev_keys'] = keys
        return action
    except Exception:
        try:
            _STATE['prev_actions'] = {}
            _STATE['prev_keys'] = {}
        except Exception:
            pass
        return {'batches': []}

# ---------------------------------------------------------------------------
# Trial-aware layer (definitions below intentionally override earlier ones).
# ---------------------------------------------------------------------------
def _base_ensure_state(obs):
    if not _STATE or int(obs.get('round', 1)) == 1:
        _init_state(obs)


def _ensure_state(obs):
    _base_ensure_state(obs)
    _STATE.setdefault('trial_attempts', 0)
    _STATE.setdefault('trial_listens', 0)
    _STATE.setdefault('trial_paid_est', 0.0)
    att = float(_STATE['trial_attempts'])
    qpay = (float(_STATE['trial_paid_est']) + 30.0) / (att + 30.0)
    qlist = (float(_STATE['trial_listens']) + 30.0) / (att + 30.0)
    _STATE['trial_q_pay'] = max(0.0, min(1.0, qpay))
    _STATE['trial_q_listen'] = max(0.0, min(1.0, qlist))


def _consume_events(obs):
    r = int(obs.get('round', 1))
    prev = r - 1
    if prev < 1 or _STATE.get('processed_week') == prev:
        return
    info = _STATE['info']
    table = _STATE['table']
    prev_keys = _STATE.get('prev_keys', {})
    prev_actions = _STATE.get('prev_actions', {})
    trial_sent_events = 0
    trial_listen_events = 0

    for row in obs.get('events', []) or []:
        try:
            i = int(row[0]); sent = int(row[1]); release = int(row[2])
            trial = int(row[3]); disc = int(row[4]); listened = int(row[5])
            prog = int(row[6]); paid = int(row[7]); refund = int(row[8]); revoke = int(row[9])
        except Exception:
            continue
        d = info.get(i)
        if d is None:
            continue
        if listened:
            if not d['listen_weeks'] or d['listen_weeks'][-1] != prev:
                d['listen_weeks'].append(prev)
                d['listen_weeks'].sort()
        if paid > 0:
            d['ever_ordered'] = True
            d['orders'].append((prev, paid, refund))
            if refund:
                d['refunds'] += 1
            else:
                d['retained'] += 1
                d['end_week'] = max(d['end_week'], prev + 3)
        if revoke:
            d['revokes'] += 1

        if sent and i in prev_keys:
            act = prev_actions.get(i)
            was_trial = bool(act[1]) if act is not None else bool(trial)
            if was_trial:
                trial_sent_events += 1
                if listened:
                    trial_listen_events += 1
            else:
                keys = _level_keys(prev_keys[i])
                msg_type = 2 if disc > 0 else 1
                _add_counts(table, keys, msg_type,
                            1 if paid > 0 else 0,
                            1 if paid > 0 and not refund else 0,
                            1 if listened else 0)

    if trial_sent_events > 0:
        _STATE['trial_attempts'] += trial_sent_events
        _STATE['trial_listens'] += trial_listen_events
        receipt = obs.get('receipt') or {}
        try:
            paid_trials = float(receipt.get('trial_fen', 0)) / 165.0
        except Exception:
            paid_trials = 0.0
        _STATE['trial_paid_est'] += max(0.0, paid_trials)
        att = float(_STATE['trial_attempts'])
        qpay = (float(_STATE['trial_paid_est']) + 30.0) / (att + 30.0)
        qlist = (float(_STATE['trial_listens']) + 30.0) / (att + 30.0)
        _STATE['trial_q_pay'] = max(0.0, min(1.0, qpay))
        _STATE['trial_q_listen'] = max(0.0, min(1.0, qlist))

    _STATE['processed_week'] = prev


def _select(obs):
    r = int(obs.get('round', 1))
    updates = [1 if x else 0 for x in obs.get('updates', [0, 0])]
    rivals = [1 if x else 0 for x in obs.get('rival_releases', [0, 0])]
    latest = [int(x) for x in obs.get('latest', [1, 1])]
    info_map = _STATE['info']
    avg_listens = float(_STATE.get('avg_order_listens', 2.0))
    d_hist = int(_STATE.get('d_hist', 0))
    discounts = _discount_candidates()
    q_pay = float(_STATE.get('trial_q_pay', 1.0))
    q_listen = float(_STATE.get('trial_q_listen', 1.0))

    selected = {}
    keys_by_id = {}

    for row in obs.get('listeners', []) or []:
        try:
            i = int(row[0]); work = int(row[1]); last = int(row[2])
            progress = int(row[3]); valid_to = int(row[4])
            auth = int(row[5]); contactable = int(row[6])
        except Exception:
            continue
        if contactable != 1 or auth != 1:
            continue
        if valid_to >= r:
            continue
        d = info_map.get(i)
        if d is None:
            continue
        gap = r - last
        if gap < 2:
            continue

        state = _expired_state(valid_to, r, bool(d.get('ever_ordered')))
        if state < 0:
            continue
        epgap = (r - int(valid_to)) if d.get('ever_ordered') else 99
        recent8 = _current_recent_count(d, r, last)
        k = _pack_features(work, state, _bucket_recent(recent8),
                           _bucket_gap(gap), _bucket_orders(d.get('retained', 0)),
                           _bucket_epgap(epgap), updates[work], rivals[work], 0)
        keys = _level_keys(k)
        p0r, p0a, p1r, p1a, p2rh, p2ah = _query_rates(keys)

        # Evaluate regular reminder and discounted reminders.
        best_ev = -1e9
        best_d = None
        ev0 = (p1r - p0r) * 29.0 * 0.96 - max(0.0, p1a - p0a) * avg_listens * 0.45 - 0.38
        if ev0 > best_ev:
            best_ev = ev0
            best_d = 0
        for disc in discounts:
            if disc <= 0:
                continue
            p2r = _discount_rate(p1r, p2rh, disc, d_hist)
            p2a = _discount_rate(p1a, p2ah, disc, d_hist)
            inc_rev = (p2r * (29.0 - disc) - p0r * 29.0) * 0.96
            inc_roy = max(0.0, p2a - p0a) * avg_listens * 0.45
            ev = inc_rev - inc_roy - 0.38
            if ev > best_ev:
                best_ev = ev
                best_d = disc

        # Trial: expired recipient pays 1.65 and listens, but cannot buy a
        # membership this week.  The historical counterfactual may have renewed
        # at the natural rate p0r, so subtract that expected lost retained value.
        lost_value = p0r * max(0.0, 29.0 * 0.96 - avg_listens * 0.45)
        trial_ev = q_pay * 1.65 - q_listen * 0.45 - 0.38 - lost_value
        use_trial = False
        if q_pay > 0.02 and trial_ev > 0.02 and trial_ev > best_ev + 0.02:
            use_trial = True

        if use_trial:
            chosen_ev = trial_ev
            chosen_d = 0
        else:
            chosen_ev = best_ev
            chosen_d = best_d

        if chosen_d is None or chosen_ev <= 0.02:
            continue
        theme = _choose_theme(work, progress, latest, updates)
        selected[i] = (theme, use_trial, int(chosen_d if not use_trial else 0))
        keys_by_id[i] = k

    return selected, keys_by_id

# Safe final override: do not send trial offers without reliable trial economics.
_old_select = _select


def _select(obs):
    selected, keys = _old_select(obs)
    # Drop trial branches; keep only paid-message/discount branches.  The
    # contract's scoring subtracts trial fees, so an unverified trial can turn
    # a positive order response into negative incremental contribution.
    out = {}
    out_keys = {}
    for i, (theme, trial, disc) in selected.items():
        if trial:
            continue
        out[i] = (theme, False, int(disc))
        if i in keys:
            out_keys[i] = keys[i]
    return out, out_keys

def _g(msg, field, prior):
    return max(0.0, min(1.0, _global_rate(msg, field, prior)))


def _strat_effect(msg, base, field):
    t1 = _STATE['table'].get(msg)
    t0 = _STATE['table'].get(base)
    if not t1 or not t0:
        return 0.0
    d1 = t1[0]; d0 = t0[0]
    pr = 0.01 if field != 3 else 0.06
    g1 = _g(msg, field, pr); g0 = _g(base, field, pr)
    num = 0.0; den = 0
    for key, c1 in d1.items():
        n1 = c1[0]
        if n1 <= 0:
            continue
        c0 = d0.get(key)
        if c0 is not None and c0[0] > 0:
            r0 = (c0[field] + 8.0 * g0) / (c0[0] + 8.0)
        else:
            r0 = g0
        r1 = (c1[field] + 8.0 * g1) / (n1 + 8.0)
        num += n1 * (r1 - r0)
        den += n1
    return num / float(den) if den else 0.0


def _blend_effect(raw, strat, cap):
    u = 0.72 * max(0.0, min(cap, strat)) + 0.28 * max(0.0, min(cap, raw))
    return max(0.0, min(cap, u))


def _final_rates_v2(keys):
    tb = _STATE['table']
    p0r = _query_rate(tb, 0, keys, 2, 0.008)
    p0a = max(p0r, _query_rate(tb, 0, keys, 1, 0.011))
    p0l = max(0.0, min(1.0, _query_rate(tb, 0, keys, 3, 0.06)))

    p1r_raw = _query_rate(tb, 1, keys, 2, p0r)
    p1a_raw = _query_rate(tb, 1, keys, 1, p0a)
    p1l_raw = _query_rate(tb, 1, keys, 3, p0l)
    u1r = _blend_effect(p1r_raw - p0r, _strat_effect(1, 0, 2), 0.16)
    u1a = _blend_effect(p1a_raw - p0a, _strat_effect(1, 0, 1), 0.20)
    u1l = _blend_effect(p1l_raw - p0l, _strat_effect(1, 0, 3), 0.30)
    p1r = min(0.95, p0r + 0.65 * u1r)
    p1a = min(0.97, max(p1r, p0a + 0.65 * u1a))
    p1l = min(0.97, p0l + 0.60 * u1l)

    p2r_raw = _query_rate(tb, 2, keys, 2, p1r)
    p2a_raw = _query_rate(tb, 2, keys, 1, p1a)
    p2l_raw = _query_rate(tb, 2, keys, 3, p1l)
    u2r = _blend_effect(p2r_raw - p1r, _strat_effect(2, 1, 2), 0.30)
    u2a = _blend_effect(p2a_raw - p1a, _strat_effect(2, 1, 1), 0.30)
    u2l = _blend_effect(p2l_raw - p1l, _strat_effect(2, 1, 3), 0.35)
    p2r_h = min(0.97, p1r + 0.60 * u2r)
    p2a_h = min(0.98, max(p2r_h, p1a + 0.60 * u2a))
    p2l_h = min(0.98, p1l + 0.55 * u2l)
    return p0r, p0a, p0l, p1r, p1a, p1l, p2r_h, p2a_h, p2l_h


def _disc_rate_v2(p1, p2h, d, dh):
    if d <= 0 or dh <= 0 or p2h <= p1:
        return p1
    ratio = float(d) / float(dh)
    if ratio <= 1.0:
        scale = ratio ** 0.65
    else:
        scale = 1.0 + 0.22 * math.log(ratio)
        if scale > 1.25:
            scale = 1.25
    return max(p1, min(0.98, p1 + (p2h - p1) * scale))


def _final_select_v2(obs):
    r = int(obs.get('round', 1))
    updates = [1 if x else 0 for x in obs.get('updates', [0, 0])]
    rivals = [1 if x else 0 for x in obs.get('rival_releases', [0, 0])]
    latest = [int(x) for x in obs.get('latest', [1, 1])]
    info_map = _STATE['info']
    d_hist = int(_STATE.get('d_hist', 0))
    if d_hist > 0:
        discounts = range(1, min(28, max(12, 2 * d_hist)) + 1)
    else:
        discounts = ()
    selected = {}
    keys_by_id = {}
    for row in obs.get('listeners', []) or []:
        try:
            i = int(row[0]); work = int(row[1]); last = int(row[2])
            progress = int(row[3]); valid_to = int(row[4])
            auth = int(row[5]); contactable = int(row[6])
        except Exception:
            continue
        if auth != 1 or contactable != 1 or valid_to >= r:
            continue
        d = info_map.get(i)
        if d is None:
            continue
        gap = r - last
        if gap < 2:
            continue
        state = _expired_state(valid_to, r, bool(d.get('ever_ordered')))
        if state < 0:
            continue
        epgap = (r - int(valid_to)) if d.get('ever_ordered') else 99
        recent8 = _current_recent_count(d, r, last)
        k = _pack_features(work, state, _bucket_recent(recent8), _bucket_gap(gap), _bucket_orders(d.get('retained', 0)), _bucket_epgap(epgap), updates[work], rivals[work], 0)
        keys = _level_keys(k)
        (p0r, p0a, p0l, p1r, p1a, p1l, p2r_h, p2a_h, p2l_h) = _final_rates_v2(keys)
        ev0 = ((p1r - p0r) * 29.0 * 0.96 - max(0.0, p1l - p0l) * 0.45 - 0.38)
        best_ev = ev0
        best_d = 0
        for disc in discounts:
            p2r = _disc_rate_v2(p1r, p2r_h, disc, d_hist)
            p2l = _disc_rate_v2(p1l, p2l_h, disc, d_hist)
            inc_rev = (p2r * (29.0 - disc) - p0r * 29.0) * 0.96
            inc_l = max(0.0, p2l - p0l)
            ev = inc_rev - inc_l * 0.45 - 0.38
            if ev > best_ev + 1e-12:
                best_ev = ev
                best_d = disc
        threshold = 0.035 if best_d == 0 else 0.080
        if best_d is None or best_ev <= threshold:
            continue
        theme = _choose_theme(work, progress, latest, updates)
        selected[i] = (theme, False, int(best_d))
        keys_by_id[i] = k
    return selected, keys_by_id


_select = _final_select_v2
