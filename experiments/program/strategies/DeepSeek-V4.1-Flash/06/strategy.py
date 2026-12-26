import math
from collections import deque

SEGS = ('stand', 'walk', 'office')
SHOES = ('flex', 'support')
SIZES = tuple(range(36, 44))
PRICE = {'flex': 299, 'support': 369}
COST = {'flex': 126, 'support': 168}
OUT = 8.5
REV = 11.0
COMM = 0.05
REG = (8, 15, 22, 29, 36)
PRIOR_SIZE_RAW = {36: 0.6, 37: 1.0, 38: 1.4, 39: 1.7, 40: 1.7, 41: 1.4, 42: 1.0, 43: 0.6}
_ps = sum(PRIOR_SIZE_RAW.values())
PRIOR_SIZE = {k: v / _ps for k, v in PRIOR_SIZE_RAW.items()}

ST = {}

def reset_state():
    global ST
    ST = {
        'actions': {},
        'receipts': {},
        'daily': {},
        'gross': {},
        'exch': {},
        'due': {},
        'fit_rows': deque(maxlen=600),
        'sum_gross': 0.0,
        'sum_entries': 0.0,
        'sum_checkout': 0.0,
        'sum_consult': 0.0,
        'entries_ewma': None,
        'orders_ewma': None,
        'organic_ewma': None,
        'brand_ewma': None,
        'seg_mem': {},
        'research_asked': False,
    }

def ensure_state():
    if not ST:
        reset_state()
    defaults = {
        'actions': {}, 'receipts': {}, 'daily': {}, 'gross': {}, 'exch': {},
        'due': {}, 'fit_rows': deque(maxlen=600), 'sum_gross': 0.0,
        'sum_entries': 0.0, 'sum_checkout': 0.0, 'sum_consult': 0.0,
        'entries_ewma': None, 'orders_ewma': None, 'organic_ewma': None,
        'brand_ewma': None, 'seg_mem': {}, 'research_asked': False,
    }
    for k, v in defaults.items():
        ST.setdefault(k, v)

def g(o, k, d=None):
    if isinstance(o, dict):
        return o.get(k, d)
    return d

def num(x, d=0):
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return d
        return v
    except Exception:
        return d

def clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x

def mget(m, s, d=0):
    if not isinstance(m, dict):
        return d
    v = m.get(str(s))
    if v is None:
        v = m.get(s, d)
    return v

def size_map(m):
    out = {}
    for s in SIZES:
        out[s] = int(round(num(mget(m, s, 0), 0)))
    return out

def shoe_map(o):
    o = o if isinstance(o, dict) else {}
    return {sh: size_map(o.get(sh, {})) for sh in SHOES}

def shoe_sum(stock, sh):
    return sum(stock[sh][s] for s in SIZES)

def total_stock(stock):
    return sum(shoe_sum(stock, sh) for sh in SHOES)


def _safe_rate(a, b, prior_a=1.0, prior_b=20.0):
    return clamp((num(a, 0.0) + prior_a) / max(1e-9, num(b, 0.0) + prior_b), 0.0, 1.0)

def _nfloat(x, d=0.0):
    return num(x, d)

def _fittings_from_receipt(rec):
    rows = g(rec, 'fittings', [])
    if not isinstance(rows, list):
        return []
    return [r for r in rows if isinstance(r, dict)]

def ingest(obs, day):
    if day <= 1:
        reset_state()
        ensure_state()
    prev = day - 1
    if prev <= 0:
        return
    if prev in ST['receipts'] and prev in ST['daily'] and ST['daily'][prev].get('seen_market'):
        return
    recent = g(obs, 'recent', {})
    if isinstance(recent, dict) and recent:
        ST['receipts'][prev] = recent
        dd = ST['daily'].setdefault(prev, {})
        dd['recent'] = recent
        entries = int(round(num(g(recent, 'store_entries', 0), 0)))
        gross = int(round(num(g(recent, 'gross_orders', 0), 0)))
        kept = int(round(num(g(recent, 'kept', 0), 0)))
        refunds = int(round(num(g(recent, 'refunds', 0), 0)))
        exchanges = int(round(num(g(recent, 'exchanges', 0), 0)))
        outbound = int(round(num(g(recent, 'outbound_pairs', 0), 0)))
        restock = int(round(num(g(recent, 'return_restock', 0), 0)))
        damaged = int(round(num(g(recent, 'damaged', 0), 0)))
        cons = int(round(num(g(recent, 'consultations', 0), 0)))
        dd['entries'] = entries
        dd['gross'] = gross
        dd['kept'] = kept
        dd['refunds'] = refunds
        dd['exchanges'] = exchanges
        dd['outbound'] = outbound
        dd['restock'] = restock
        dd['damaged'] = damaged
        dd['consultations'] = cons
        ST['gross'][prev] = gross
        ST['exch'][prev] = exchanges
        ST['sum_gross'] += float(gross)
        ST['sum_entries'] += float(entries)
        slots = g(recent, 'service_slots', {})
        slots = slots if isinstance(slots, dict) else {}
        dd['slots'] = {k: int(round(num(v, 0))) for k, v in slots.items()}
        ST['sum_checkout'] += max(0.0, num(slots.get('checkout_slots', 0), 0.0))
        ST['sum_consult'] += max(0.0, num(slots.get('consult_slots', 0), 0.0))
        if ST['orders_ewma'] is None:
            ST['orders_ewma'] = float(gross)
        else:
            ST['orders_ewma'] = 0.68 * ST['orders_ewma'] + 0.32 * float(gross)
        if ST['entries_ewma'] is None:
            ST['entries_ewma'] = float(entries)
        else:
            ST['entries_ewma'] = 0.68 * ST['entries_ewma'] + 0.32 * float(entries)
        for r in _fittings_from_receipt(recent):
            ST['fit_rows'].append(r)
    last = g(g(obs, 'discovery', {}), 'last_market', {})
    if isinstance(last, dict) and last:
        dd = ST['daily'].setdefault(prev, {})
        dd['market'] = last
        dd['seen_market'] = True
        brand = g(last, 'brand', {})
        pools = g(last, 'pool', {})
        other = g(last, 'other', {})
        so = g(last, 'store_orders', {})
        paid = sum(max(0, int(round(num(mget(brand, s, 0), 0)))) for s in SEGS)
        dd['paid'] = paid
        dd['paid_fen'] = int(round(num(g(last, 'paid_fen', 0), 0)))
        dd['store_orders'] = {s: max(0, int(round(num(mget(so, s, 0), 0)))) for s in SEGS}
        dd['brand'] = {s: max(0, int(round(num(mget(brand, s, 0), 0)))) for s in SEGS}
        dd['pool'] = {s: max(0, int(round(num(mget(pools, s, 0), 0)))) for s in SEGS}
        dd['other'] = {s: max(0, int(round(num(mget(other, s, 0), 0)))) for s in SEGS}
        entries = max(0.0, num(dd.get('entries', 0), 0.0))
        gross = max(0.0, num(dd.get('gross', sum(dd['store_orders'].values())), 0.0))
        if paid > 0 and entries >= paid:
            organic_entries = max(1.0, entries - float(paid))
            conv_total = gross / max(1.0, entries)
            # Paid conversion estimate from the residual, using the current
            # organic-conversion estimate as the baseline.
            base_org = ST.get('organic_conv') or 0.055
            paid_orders = max(0.0, gross - base_org * organic_entries)
            est_pc = clamp(paid_orders / float(paid), 0.02, 0.55)
            old = ST.get('paid_conv')
            if old is None:
                ST['paid_conv'] = est_pc
            else:
                w = clamp(float(paid) / (float(paid) + 25.0), 0.0, 0.6)
                ST['paid_conv'] = (1.0 - w) * old + w * est_pc
            # Organic estimate from the same decomposition when paid share is
            # not overwhelming; otherwise retain the prior.
            if paid <= max(5.0, entries * 0.55):
                org_est = max(0.0, gross - ST.get('paid_conv', 0.08) * paid) / organic_entries
                org_est = clamp(org_est, 0.01, 0.35)
                old_o = ST.get('organic_conv')
                ST['organic_conv'] = org_est if old_o is None else (0.72 * old_o + 0.28 * org_est)
        else:
            conv_total = gross / max(1.0, entries)
            org_est = clamp(conv_total, 0.01, 0.35)
            old_o = ST.get('organic_conv')
            ST['organic_conv'] = org_est if old_o is None else (0.75 * old_o + 0.25 * org_est)
            ST['paid_conv'] = clamp((ST.get('paid_conv') or conv_total), 0.02, 0.5)
        dd['conv_total'] = gross / max(1.0, entries)
        dd['conv_paid_est'] = ST.get('paid_conv', 0.08)
        dd['conv_org_est'] = ST.get('organic_conv', 0.055)
        # Update segment order EWMA, with a weak prior of 1 order per segment.
        seg_ew = ST.setdefault('seg_orders_ewma', {s: 2.0 for s in SEGS})
        for s in SEGS:
            seg_ew[s] = 0.70 * seg_ew.get(s, 2.0) + 0.30 * float(dd['store_orders'].get(s, 0))
    # Current morning observations that must be retained for tomorrow's due
    # forecast and for measuring ring capacity.
    dd = ST['daily'].setdefault(day, {})
    ch = g(obs, 'channel', {})
    dd['due'] = max(0, int(round(num(g(ch, 'aftercare_due', 0), 0))))
    dd['stock'] = shoe_map(g(obs, 'stock', {}))
    dd['supply'] = shoe_map(g(obs, 'supply', {}))
    dd['slots_now'] = int(round(num(g(ch, 'permanent_slots', 0), 0))) + int(round(num(g(ch, 'temp_slots', 0), 0)))
    ST['due'][day] = dd['due']

def _shoe_stats():
    shoe_counts = {sh: 0.0 for sh in SHOES}
    size_counts = {(sh, s): 2.0 * PRIOR_SIZE[s] for sh in SHOES for s in SIZES}
    for r in ST.get('fit_rows', []):
        if int(round(num(g(r, 'attempt', 0), 0))) != 0:
            continue
        sh = g(r, 'shoe', '')
        s = int(round(num(g(r, 'size', 0), 0)))
        pairs = max(1, int(round(num(g(r, 'pairs', 1), 1))))
        if sh in SHOES and s in SIZES:
            size_counts[(sh, s)] += float(pairs)
            shoe_counts[sh] += float(pairs)
    total = shoe_counts['flex'] + shoe_counts['support']
    if total <= 0.0:
        shoe_share = {'flex': 0.58, 'support': 0.42}
    else:
        shoe_share = {'flex': shoe_counts['flex'] / total, 'support': shoe_counts['support'] / total}
    size_share = {}
    for sh in SHOES:
        denom = max(1.0, sum(size_counts[(sh, s)] for s in SIZES))
        for s in SIZES:
            size_share[(sh, s)] = size_counts[(sh, s)] / denom
    return shoe_share, size_share

def _outcome_rates():
    kept = refunded = exchanged = 0.0
    reasons = {'size': 0.0, 'width': 0.0, 'use': 0.0, 'change': 0.0, '': 0.0}
    total = 0.0
    exch_pairs = 0.0
    exch_total = 0.0
    for r in ST.get('fit_rows', []):
        att = int(round(num(g(r, 'attempt', 0), 0)))
        pairs = max(1, int(round(num(g(r, 'pairs', 1), 1))))
        out = g(r, 'outcome', '')
        rsn = g(r, 'reason', '')
        if att == 0:
            total += pairs
            if out == 'kept':
                kept += pairs
            elif out == 'refunded':
                refunded += pairs
            elif out == 'exchanged':
                exchanged += pairs
            if rsn in reasons:
                reasons[rsn] += pairs
        elif att == 1:
            exch_total += pairs
            if out == 'kept':
                exch_pairs += pairs
    # Dirichlet-like priors suited to a well-run shoe store.
    prior_total = 18.0
    rates = {
        'kept': (kept + 11.0) / (total + prior_total),
        'refunded': (refunded + 5.0) / (total + prior_total),
        'exchanged': (exchanged + 2.0) / (total + prior_total),
    }
    s = sum(rates.values())
    for k in rates:
        rates[k] = rates[k] / s
    rsum = sum(reasons.values()) + 10.0
    reason_rate = {k: (v + (2.0 if k == 'size' else 1.5 if k in ('width', 'use', 'change') else 1.0)) / rsum for k, v in reasons.items()}
    eligible = clamp(reason_rate.get('size', 0.2) * 0.95, 0.05, 0.45)
    second_keep = (exch_pairs + 2.0) / (exch_total + 3.0)
    return rates, reason_rate, eligible, clamp(second_keep, 0.25, 0.9)


def _future_regular(day, committed):
    rem = sum(1 for rd in REG if rd > day)
    out = {}
    for sh in SHOES:
        sm = size_map(committed.get(sh, {}) if isinstance(committed, dict) else {})
        out[sh] = {s: sm[s] * rem / 5.0 for s in SIZES}
    return out

def _daily_orders(obs, day, stock, committed):
    ew = ST.get('orders_ewma')
    if ew is not None and ew > 0:
        return max(1.0, ew)
    total = total_stock(stock) + sum(
        sum(size_map((committed or {}).get(sh, {})).values()) for sh in SHOES
    )
    return max(4.0, total / 46.0)

def _effective_days(day):
    action = max(0, 42 - day + 1)
    return action + 2.5

def _shoe_coverage(day, stock, committed, daily_orders):
    future = _future_regular(day, committed)
    out = {}
    for sh in SHOES:
        supply = sum(stock[sh][s] + future[sh][s] for s in SIZES)
        out[sh] = max(0.0, supply)
    return out, future

def _size_availability(stock, future, shoe, size_share):
    den = sum(size_share.get((shoe, s), 0.0) for s in SIZES)
    if den <= 1e-9:
        return 0.0
    num = 0.0
    for s in SIZES:
        w = size_share.get((shoe, s), 0.0)
        if stock[shoe][s] > 0:
            num += w
        elif stock[shoe][s] + future[shoe][s] > 0:
            num += 0.55 * w
        else:
            num += 0.10 * w
    return clamp(num / den, 0.0, 1.0)

def _purpose_shares(obs, seg):
    ch = g(obs, 'channel', {})
    purp = g(ch, 'inquiry_purpose', {})
    p = g(purp, seg, {}) if isinstance(purp, dict) else {}
    f = max(0.0, num(g(p, 'fit_questions', 0), 0.0))
    w = max(0.0, num(g(p, 'wear_questions', 0), 0.0))
    s = max(0.0, num(g(p, 'style_questions', 0), 0.0))
    tot = f + w + s
    if tot <= 0:
        if seg == 'office':
            return 0.34, 0.23, 0.43
        return 0.37, 0.38, 0.25
    return f / tot, w / tot, s / tot

def _research_seg(obs, seg):
    r = g(obs, 'research', {})
    by = g(r, 'by_segment', {})
    d = g(by, seg, {}) if isinstance(by, dict) else {}
    sample = max(1.0, num(g(d, 'sample', 0), 0.0))
    wide = clamp(num(g(d, 'wide_foot', 0), 0.0) / sample, 0.0, 1.0)
    longw = clamp(num(g(d, 'long_walk', 0), 0.0) / sample, 0.0, 1.0)
    return wide, longw, sample

def _sustainable_coupon(shoe, target_margin):
    p = PRICE.get(shoe, 299)
    c = COST.get(shoe, 126)
    raw = p - (target_margin + c + OUT) / 0.95
    return int(max(0, min(299, math.floor(raw))))

def _coupon_for(shoe, rival_focus, rival_offer):
    if rival_focus != shoe or rival_offer <= 0:
        return 0
    cap = _sustainable_coupon(shoe, 30.0)
    if cap <= 0:
        return 0
    return int(min(rival_offer, cap, 299))

def _expected_order_value(shoe, coupon, day):
    rates, reasons, eligible, p2 = _outcome_rates()
    p = PRICE.get(shoe, 299) - float(coupon)
    if p <= 0:
        return 0.0
    c = float(COST.get(shoe, 126))
    margin = 0.95 * p - c - OUT
    dmg = 0.04
    ref_loss = -OUT - REV - dmg * c
    exc_loss = -OUT - REV - OUT + p2 * (0.95 * p - c) - (1.0 - p2) * (REV + dmg * c)
    keep = max(0.0, rates.get('kept', 0.65))
    ref = max(0.0, rates.get('refunded', 0.25))
    exc = max(0.0, rates.get('exchanged', 0.10))
    val = keep * margin + ref * ref_loss + exc * exc_loss
    # Page/guide/consult quality improves slightly with a fit-oriented journey.
    if day >= 37:
        val *= max(0.55, 1.0 - (day - 36) * 0.065)
    return max(0.0, val)

def _choose_offer(obs, day, stock, committed, daily_orders):
    market = g(obs, 'market', {})
    ch = g(obs, 'channel', {})
    disc = g(obs, 'discovery', {})
    heat = g(market, 'segment_heat', {})
    intent = g(disc, 'intent_index', {})
    enq = g(ch, 'enquiries', {})
    floor = g(disc, 'floor_yuan', {})
    last = g(disc, 'last_market', {})
    lst_so = g(last, 'store_orders', {})
    rival_focus = str(g(market, 'rival_focus', 'flex'))
    rival_offer = max(0, int(round(num(g(market, 'rival_offer_yuan', 0), 0))))
    shoe_share, size_share = _shoe_stats()
    supply_shoe, future = _shoe_coverage(day, stock, committed, daily_orders)
    eff = _effective_days(day)
    seg_ew = ST.get('seg_orders_ewma', {s: 2.0 for s in SEGS})
    enq_vals = [max(0.0, num(g(enq, s, 0), 0.0)) for s in SEGS]
    enq_sum = sum(enq_vals) or 1.0
    last_vals = [max(0.0, num(g(lst_so, s, 0), 0.0)) for s in SEGS]
    last_avg = sum(last_vals) / 3.0 if sum(last_vals) > 0 else max(1.0, daily_orders / 1.5)
    aff = {
        'stand': {'support': 1.30, 'flex': 0.74},
        'walk': {'flex': 1.30, 'support': 0.72},
        'office': {'flex': 1.12, 'support': 0.92},
    }
    best = None
    for s in SEGS:
        h = clamp(num(g(heat, s, 100), 100.0) / 100.0, 0.35, 2.2)
        it = clamp(num(g(intent, s, 100), 100.0) / 100.0, 0.35, 2.5)
        es = max(0.0, num(g(enq, s, 0), 0.0)) / enq_sum
        last_ratio = max(0.2, num(g(lst_so, s, 0), 0.0)) / max(1.0, last_avg)
        seg_ew_ratio = max(0.3, num(seg_ew.get(s, 2.0), 2.0)) / max(1.0, daily_orders / 1.5)
        base = 0.48 + 0.30 * h + 0.23 * it + 0.18 * min(2.0, es * 3.0) + 0.12 * min(1.8, last_ratio) + 0.08 * min(1.6, seg_ew_ratio)
        wide, longw, _ = _research_seg(obs, s)
        if s == 'walk':
            base *= 0.95 + 0.25 * longw
        elif s == 'stand':
            base *= 0.98 + 0.12 * longw
        else:
            base *= 1.0 + 0.04 * longw
        for sh in SHOES:
            if sum(stock[sh].values()) <= 0 and sum(future[sh].values()) <= 0:
                continue
            demand_shoe = max(1.0, daily_orders * eff * max(0.08, shoe_share.get(sh, 0.5)))
            cov = supply_shoe[sh] / demand_shoe
            inv_mult = 1.0
            if cov > 1.05:
                inv_mult = 1.0 + min(0.55, (cov - 1.05) * 0.70)
            elif cov < 0.72:
                inv_mult = 0.72 + 0.30 * max(0.0, cov / 0.72)
            avail = _size_availability(stock, future, sh, size_share)
            avail_mult = 0.38 + 0.62 * avail
            if avail < 0.30:
                avail_mult *= 0.60
            coupon = _coupon_for(sh, rival_focus, rival_offer)
            margin_mult = (0.98 if sh == 'support' else 1.00)
            comp = 1.0
            if rival_focus == sh:
                if rival_offer <= 0:
                    comp = 0.97
                elif coupon >= rival_offer:
                    comp = 0.99
                elif coupon > 0:
                    comp = 0.88
                else:
                    comp = 0.73
            val = max(1.0, _expected_order_value(sh, coupon, day))
            val_mult = clamp(val / 130.0, 0.45, 1.35)
            score = base * aff[s][sh] * inv_mult * avail_mult * margin_mult * comp * val_mult
            # Prefer no coupon when scores are almost tied.
            score -= 0.0015 * coupon
            key = (score, -coupon, -int(g(floor, s, 0)))
            if best is None or key > best[0]:
                best = (key, s, sh, coupon)
    if best is None:
        return 'office', 'flex', 0
    return best[1], best[2], int(best[3])

def _choose_page_guide(obs, seg, shoe, total_slots, aftercare_due, day):
    fitq, wearq, styleq = _purpose_shares(obs, seg)
    wide, longw, _ = _research_seg(obs, seg)
    scores = {
        'look': styleq + (0.16 if seg == 'office' else 0.02),
        'fit': fitq + 0.22 * wide + (0.04 if shoe == 'support' else 0.02),
        'test': wearq + 0.20 * longw + (0.10 if seg == 'stand' else 0.06 if seg == 'walk' else 0.0),
    }
    page = max(('look', 'fit', 'test'), key=lambda k: scores[k])
    # A chart is free and generally improves fit comprehension. Use consult
    # only when fit demand is high and capacity is clearly spare.
    guide = 'chart'
    res = _choose_exchange_reserve_preview(obs, total_slots, aftercare_due)
    spare = total_slots - res
    if (page == 'fit' and fitq >= 0.40 and day <= 35 and total_slots >= 18 and
            spare >= max(6, int(entries_guess() * 0.10)) and aftercare_due <= total_slots * 0.30):
        guide = 'consult'
    return page, guide, fitq, wearq, styleq

def entries_guess():
    ew = ST.get('entries_ewma')
    if ew is not None:
        return max(10.0, ew)
    return 90.0

def _choose_exchange_reserve_preview(obs, total_slots, aftercare_due):
    if total_slots <= 0 or aftercare_due <= 0:
        return 0
    _, _, eligible, _ = _outcome_rates()
    expected = aftercare_due * eligible * 0.82
    pct = int(math.ceil(100.0 * expected / max(1.0, float(total_slots))))
    if pct < 4:
        pct = 4
    if pct > 78:
        pct = 78
    return int(math.floor(total_slots * pct / 100.0))


def _realized_exchange_rate(day):
    ex = 0.0
    due = 0.0
    for d in range(1, day):
        rec = ST['receipts'].get(d)
        if not isinstance(rec, dict):
            continue
        dr = int(round(num(ST['daily'].get(d, {}).get('due', ST['due'].get(d, 0)), 0)))
        if dr <= 0:
            continue
        ex += max(0.0, num(g(rec, 'exchanges', 0), 0.0))
        due += float(dr)
    return clamp((ex + 2.0) / (due + 22.0), 0.035, 0.45)

def _choose_reserve_pct(obs, day, total_slots, aftercare_due):
    if total_slots <= 0 or aftercare_due <= 0:
        return 0
    ch = g(obs, 'channel', {})
    late = bool(g(ch, 'late_handover', False))
    if not late:
        return 100
    rate = _realized_exchange_rate(day)
    want = min(float(aftercare_due), max(1.0, aftercare_due * rate + 0.75))
    pct = int(math.ceil(100.0 * want / float(total_slots)))
    min_one = int(math.ceil(100.0 / float(total_slots)))
    return int(clamp(max(4, pct, min_one), 4, 90))

def _choose_agency(obs, day):
    ch = g(obs, 'channel', {})
    tom = g(ch, 'tomorrow_agency', {})
    pool = max(0, int(round(num(g(tom, 'pool_slots', 0), 0))))
    minp = max(0, int(round(num(g(tom, 'min_yuan_per_slot', 0), 0))))
    if pool <= 0:
        return 0, 0
    perm = max(0, int(round(num(g(ch, 'permanent_slots', 0), 0))))
    due_next = 0
    if day >= 6:
        src = day - 5
        due_next = int(round(num(ST['gross'].get(src, 0), 0.0))) + int(round(num(ST['exch'].get(src, 0), 0.0)))
    if due_next < 0:
        due_next = 0
    ent = ST.get('entries_ewma')
    if ent is None:
        ent = entries_guess()
    ent = max(10.0, float(ent))
    manual_rate = clamp((ST.get('sum_checkout', 0.0) + ST.get('sum_consult', 0.0) + 2.0) / (ST.get('sum_entries', 0.0) + 35.0), 0.025, 0.32)
    workload = float(due_next) + ent * manual_rate * 1.10 + 1.0
    shortage = workload - float(perm)
    if due_next == 0 and shortage < 1.6:
        return 0, 0
    if shortage <= 0.5:
        return 0, 0
    req = max(1, min(pool, int(math.ceil(shortage))))
    bid = minp + 1
    if minp >= 6:
        bid = minp + max(1, minp // 8)
    last_act = ST['actions'].get(day - 1, {})
    last_req = int(round(num(g(last_act, 'agency_slots', 0), 0)))
    last_rec = ST['receipts'].get(day - 1, {})
    aw = g(last_rec, 'agency_award', {})
    if last_req > 0 and isinstance(aw, dict) and aw:
        own = max(0, int(round(num(g(aw, 'own', 0), 0))))
        asked = max(last_req, int(round(num(g(aw, 'requested', last_req), 0))))
        cap = max(0, int(round(num(g(aw, 'capacity', pool), 0))))
        if own < asked and own < cap:
            prev_bid = max(0, int(round(num(g(last_act, 'agency_bid_yuan', minp), 0))))
            bid = max(bid, prev_bid + 2)
    max_bid = 38 if due_next > 0 else 22
    if minp > max_bid:
        return 0, 0
    bid = int(clamp(bid, minp + 1, max_bid))
    if isinstance(last_rec, dict):
        ss = g(last_rec, 'service_slots', {})
        if isinstance(ss, dict):
            unused = max(0, int(round(num(g(ss, 'unused_slots', 0), 0))))
            own_prev = int(round(num(g(ss, 'temp_slots', 0), 0)))
            if unused >= 2 and own_prev > 0:
                req = max(0, req - max(1, unused // 2))
    return int(req), int(bid)

def _choose_restock(day, stock, supply, committed, daily_orders):
    if day < 3 or day > 40:
        return None
    shoe_share, size_share = _shoe_stats()
    future = _future_regular(day, committed)
    eff = _effective_days(day)
    total_demand = max(1.0, float(daily_orders) * eff)
    best = None
    for sh in SHOES:
        sh_dem = total_demand * max(0.08, shoe_share.get(sh, 0.5))
        for s in SIZES:
            daily_sku = max(0.02, sh_dem / max(1.0, eff) * size_share.get((sh, s), PRIOR_SIZE[s]))
            demand = sh_dem * size_share.get((sh, s), PRIOR_SIZE[s])
            cover = float(stock[sh][s]) + 1.10 * float(future[sh][s])
            need = demand - cover
            if need <= 1.2:
                continue
            if day > 38 and need < 4.0:
                continue
            cur = float(stock[sh][s])
            urgent = cur <= max(0.0, 2.0 * daily_sku)
            if not urgent and need < max(2.0, 3.5 * daily_sku):
                continue
            avail = int(supply[sh][s])
            if avail <= 0:
                continue
            want = min(float(avail), need * 0.62, 6.0)
            if want < 1.0:
                continue
            pairs = max(1, int(math.floor(want)))
            score = need * 1.8 + daily_sku * 1.5 + (4.0 if urgent else 0.0)
            if best is None or score > best[0]:
                best = (score, sh, s, pairs)
    if best is None:
        return None
    return {'shoe': best[1], 'size': int(best[2]), 'pairs': int(best[3])}

def _choose_visit(obs, day, seg, shoe, coupon, total_slots, aftercare_due, stock, committed, daily_orders):
    disc = g(obs, 'discovery', {})
    floor = max(0, int(round(num(g(g(disc, 'floor_yuan', {}), seg, 0), 0))))
    wallet_fen = max(0, int(round(num(g(disc, 'wallet_fen', 0), 0))))
    wallet_yuan = wallet_fen / 100.0
    if floor <= 0 or wallet_yuan <= 0:
        return 0, 0
    conv = ST.get('paid_conv')
    if conv is None:
        conv = 0.09
    conv = clamp(float(conv), 0.015, 0.42)
    ov = _expected_order_value(shoe, coupon, day)
    # Day 37+ orders have a shorter useful life and a larger refund risk.
    if day >= 37:
        ov *= max(0.60, 1.0 - (day - 36) * 0.055)
    v_per_visit = conv * ov
    max_bid = v_per_visit * 0.62
    if max_bid < floor + 1:
        return 0, 0

    bid = floor + max(1, int(math.ceil(floor * 0.18)))
    prev = ST['daily'].get(day - 1, {})
    prev_act = ST['actions'].get(day - 1, {})
    if (prev_act.get('audience') == seg and prev_act.get('visit_bid_yuan', 0) > 0 and
            isinstance(prev, dict) and prev.get('paid', 0) > 0):
        pool = max(0, int(prev.get('pool', {}).get(seg, 0)))
        brand = max(0, int(prev.get('brand', {}).get(seg, 0)))
        other = max(0, int(prev.get('other', {}).get(seg, 0)))
        old_bid = max(1, int(round(num(prev_act.get('visit_bid_yuan', floor), floor))))
        cap = max(0, int(round(num(prev_act.get('visit_cap_yuan', 0), 0))))
        requested = max(1, cap // old_bid) if cap >= old_bid else pool
        if pool > 0 and brand == 0:
            bid = max(bid, old_bid + max(1, old_bid // 3))
        elif pool > 0 and brand < min(pool, requested) and other > 0:
            bid = max(bid, old_bid + max(1, old_bid // 6))
        elif pool > 0 and brand >= max(1, int(min(pool, requested) * 0.9)):
            # We won most of what we asked for; test a slightly cheaper bid.
            bid = min(bid, max(floor + 1, old_bid - max(1, old_bid // 12)))
    bid = int(min(max_bid, max(floor + 1, bid)))
    if bid < floor + 1:
        return 0, 0

    # Base daily cap; adapt only when we actually received paid visits.
    base = float(ST.get('visit_cap_base', 600.0))
    if (prev_act.get('audience') == seg and prev_act.get('visit_bid_yuan', 0) > 0 and
            isinstance(prev, dict) and prev.get('paid', 0) > 0):
        paid_visits = max(1, int(prev.get('brand', {}).get(seg, 0)))
        cost = max(1.0, float(prev.get('paid_fen', 0)) / 100.0 / paid_visits)
        roi = v_per_visit / cost
        if roi >= 1.8:
            base = min(3000.0, base * 1.28)
        elif roi >= 1.25:
            base = min(2200.0, base * 1.10)
        elif roi >= 0.85:
            base = max(180.0, base * 0.93)
        else:
            base = max(80.0, base * 0.68)
    else:
        base = clamp(base, 180.0, 2200.0)
    ST['visit_cap_base'] = base

    # Pacing: do not commit a large fraction of the remaining wallet in one day.
    cap = min(base, max(float(bid), wallet_yuan * 0.12))
    if day >= 37:
        cap = min(cap, wallet_yuan * 0.06, base * 0.65)

    # Service guard: replace a wave of visits only when the store can serve it.
    if total_slots <= 0:
        cap = min(cap, float(bid))
    else:
        max_visits = max(10, int(total_slots * 5))
        if aftercare_due > total_slots * 0.60:
            max_visits = max(5, int(max_visits * 0.62))
        cap = min(cap, max_visits * bid)

    # Inventory guard: if the selected shoe has only a few days of cover, taper.
    future = _future_regular(day, committed)
    sh_stock = sum(stock[shoe][s] + future[shoe][s] for s in SIZES)
    cov_days = sh_stock / max(1.0, daily_orders * (0.18 if shoe == 'support' else 0.24))
    if cov_days < 4:
        cap *= 0.35
    elif cov_days < 8:
        cap *= 0.65
    elif cov_days > 32:
        cap *= 1.15

    cap = min(cap, wallet_yuan)
    cap_int = int(max(0, math.floor(cap)))
    # Need at least one bid's worth of cap to participate.
    if cap_int < bid:
        return 0, 0
    return int(bid), int(cap_int)

def decide(observation):
    ensure_state()
    day = max(1, int(round(num(g(observation, 'day', g(observation, 'round', 1)), 1))))
    if day in ST['actions']:
        return dict(ST['actions'][day])
    if day <= 1:
        reset_state()
        ensure_state()
    ingest(observation, day)

    stock = shoe_map(g(observation, 'stock', {}))
    supply = shoe_map(g(observation, 'supply', {}))
    season = g(observation, 'season', {})
    committed = g(season, 'committed_regular', {})
    channel = g(observation, 'channel', {})

    daily_orders = _daily_orders(observation, day, stock, committed)
    audience, shoe, coupon = _choose_offer(observation, day, stock, committed, daily_orders)
    coupon = int(clamp(coupon, 0, 299))

    total_slots = max(0, int(round(num(g(channel, 'permanent_slots', 0), 0)))) + max(0, int(round(num(g(channel, 'temp_slots', 0), 0))))
    aftercare_due = max(0, int(round(num(g(channel, 'aftercare_due', 0), 0))))

    page, guide, _, _, _ = _choose_page_guide(observation, audience, shoe, total_slots, aftercare_due, day)
    reserve_pct = _choose_reserve_pct(observation, day, total_slots, aftercare_due)
    service = 'exchange'

    restock = _choose_restock(day, stock, supply, committed, daily_orders)
    agency_slots, agency_bid = _choose_agency(observation, day)

    research = False
    if day == 1 and not bool(g(observation, 'research_busy', False)) and not ST.get('research_asked', False):
        research = True
        ST['research_asked'] = True

    visit_bid, visit_cap = _choose_visit(
        observation, day, audience, shoe, coupon, total_slots,
        aftercare_due, stock, committed, daily_orders
    )

    action = {
        'audience': audience,
        'shoe': shoe,
        'page': page,
        'guide': guide,
        'coupon_yuan': int(coupon),
        'service': service,
        'exchange_reserve_pct': int(reserve_pct),
    }
    if restock is not None:
        action['restock'] = restock
    if research:
        action['research'] = True
    if agency_slots > 0 and agency_bid > 0:
        action['agency_slots'] = int(agency_slots)
        action['agency_bid_yuan'] = int(agency_bid)
    if visit_bid > 0 and visit_cap >= visit_bid:
        action['visit_bid_yuan'] = int(visit_bid)
        action['visit_cap_yuan'] = int(visit_cap)

    ST['actions'][day] = dict(action)
    ST['last_day'] = day
    return action

__all__ = ['decide']

def _pending_cover(day, sh, s):
    # Remove already-arrived pending entries, then sum ones still to come.
    arr = ST.setdefault('pending_restock', [])
    ST['pending_restock'] = [x for x in arr if x[0] > day]
    total = 0
    for x in ST['pending_restock']:
        try:
            ad, xsh, xs, pairs = x
            if ad <= 49 and xsh == sh and int(xs) == int(s):
                total += max(0, int(pairs))
        except Exception:
            pass
    return total

def _choose_restock_adv(day, stock, supply, committed, daily_orders, obs):
    if day < 3 or day > 40:
        return None
    shoe_share, size_share = _shoe_stats()
    future = _future_regular(day, committed)
    eff = _effective_days(day)
    total_demand = max(1.0, float(daily_orders) * eff)
    season = g(obs, 'season', {})
    trade = g(season, 'tradein_fen', {})
    tcap = g(season, 'tradein_capacity', {})
    excess = g(season, 'excess_tradein_fen', {})
    best = None
    for sh in SHOES:
        sh_dem = total_demand * max(0.08, shoe_share.get(sh, 0.5))
        for s in SIZES:
            size_w = size_share.get((sh, s), PRIOR_SIZE[s])
            demand = sh_dem * size_w
            pending = _pending_cover(day, sh, s)
            cover = float(stock[sh][s]) + 1.08 * float(future[sh][s]) + float(pending)
            need = demand - cover
            if need <= 0.8:
                continue
            avail = int(supply[sh][s])
            if avail <= 0:
                continue
            # Salvage figures are in fen in the observation.
            tr_map = g(trade, sh, {})
            cap_map = g(tcap, sh, {})
            ex_map = g(excess, sh, {})
            tr = num(mget(tr_map, s, COST[sh] * 100 * 0.60), COST[sh] * 100 * 0.60) / 100.0
            cap = num(mget(cap_map, s, 9999), 9999)
            ex = num(mget(ex_map, s, tr * 100 * 0.55), tr * 100 * 0.55) / 100.0
            if ex <= 0:
                ex = tr * 0.55
            base_existing = cover
            pair_evs = []
            max_take = int(min(float(avail), 6.0, math.ceil(need)))
            for k in range(max_take):
                rem_need = need - float(k)
                if rem_need <= 0.0:
                    break
                # A mild uncertainty discount: small predicted shortfalls can
                # still fail to materialize.
                p_sell = clamp(rem_need / (rem_need + 2.0), 0.0, 0.90)
                # Approximate the marginal pair's fallback: priority salvage
                # while within the published capacity, excess thereafter.
                if base_existing + k < cap:
                    salvage = tr
                else:
                    salvage = ex
                sold_margin = 0.95 * (PRICE[sh] - 5.0) - COST[sh] - OUT
                unsold_loss = max(0.0, COST[sh] - salvage)
                ev = p_sell * sold_margin - (1.0 - p_sell) * unsold_loss
                if ev <= 1.5:
                    break
                pair_evs.append(ev)
            if not pair_evs:
                continue
            pairs = len(pair_evs)
            total_ev = sum(pair_evs)
            # Do not order very late for tiny expected gains; clearance and
            # service timing are less forgiving near the end.
            if day >= 37 and total_ev < 8.0:
                continue
            if total_ev < 3.0:
                continue
            score = total_ev + 0.08 * need
            if best is None or score > best[0]:
                best = (score, sh, s, pairs)
    if best is None:
        return None
    sh, s, pairs = best[1], best[2], best[3]
    ST.setdefault('pending_restock', []).append((day + 3, sh, s, pairs))
    return {'shoe': sh, 'size': int(s), 'pairs': int(pairs)}

def _choose_visit_adv(obs, day, seg, shoe, coupon, total_slots, aftercare_due, stock, committed, daily_orders):
    disc = g(obs, 'discovery', {})
    floor = max(0, int(round(num(g(g(disc, 'floor_yuan', {}), seg, 0), 0))))
    wallet_fen = max(0, int(round(num(g(disc, 'wallet_fen', 0), 0))))
    wallet_yuan = wallet_fen / 100.0
    if floor <= 0 or wallet_yuan <= 0:
        return 0, 0
    intent_map = g(disc, 'intent_index', {})
    intent = clamp(num(g(intent_map, seg, 100), 100.0) / 100.0, 0.35, 2.4)
    prior_conv = clamp(0.105 * intent, 0.035, 0.22)
    observed_paid = 0.0
    for d, dd in ST.get('daily', {}).items():
        if d < day and isinstance(dd, dict):
            observed_paid += max(0.0, float(dd.get('paid', 0)))
    obs_conv = ST.get('paid_conv')
    if obs_conv is None or observed_paid < 10.0:
        conv = prior_conv
    else:
        w = clamp(observed_paid / 90.0, 0.15, 0.75)
        conv = (1.0 - w) * prior_conv + w * clamp(float(obs_conv), 0.01, 0.40)
    ov = _expected_order_value(shoe, coupon, day)
    if day >= 37:
        ov *= max(0.58, 1.0 - (day - 36) * 0.055)
    vpv = conv * ov

    prev_act = ST['actions'].get(day - 1, {})
    prev_d = ST['daily'].get(day - 1, {})
    prev_bid = max(0, int(round(num(g(prev_act, 'visit_bid_yuan', 0), 0))))
    prev_seg = g(prev_act, 'audience', '')
    prev_paid = int(round(num(g(prev_d, 'paid', 0), 0)))
    prev_pool = max(0, int(round(num(g(g(prev_d, 'pool', {}), seg, 0), 0))))

    # Give early exploration a small chance to discover the true paid-visit
    # conversion.  Without some first bids an under-estimated prior would
    # permanently block all learning.
    explore = bool(day <= 7 and observed_paid < 25.0 and prev_paid == 0)
    if obs_conv is not None and observed_paid >= 25.0 and obs_conv < prior_conv * 0.55:
        explore = False

    max_bid = vpv * (0.78 if observed_paid >= 12.0 else 0.70)
    if explore:
        max_bid = max(max_bid, floor + 1.0)
    if max_bid < floor + 1:
        return 0, 0

    bid = max(floor + 1, floor + int(math.ceil(floor * 0.16)))
    if prev_seg == seg and prev_bid > 0:
        if prev_paid == 0 and prev_pool > 0:
            # Last bid did not receive any first visits; increase cautiously.
            bid = max(bid, prev_bid + max(1, prev_bid // 4))
        elif prev_paid > 0:
            got = max(0, int(round(num(g(g(prev_d, 'brand', {}), seg, 0), 0))))
            other = max(0, int(round(num(g(g(prev_d, 'other', {}), seg, 0), 0))))
            if prev_pool > 0 and got >= max(1, int(prev_pool * 0.8)) and other == 0:
                bid = min(bid, max(floor + 1, prev_bid - max(1, prev_bid // 12)))
            elif got == 0:
                bid = max(bid, prev_bid + max(1, prev_bid // 3))
    bid = int(min(max_bid, max(floor + 1, bid)))
    if bid < floor + 1:
        return 0, 0

    base = float(ST.get('visit_cap_base', 520.0))
    if prev_seg == seg and prev_bid > 0 and prev_paid > 0:
        actual_cost = max(1.0, float(g(prev_d, 'paid_fen', 0)) / 100.0 / max(1.0, float(prev_paid)))
        realized_conv = conv
        roi = (realized_conv * ov) / actual_cost
        if roi >= 1.8:
            base = min(3500.0, base * 1.28)
        elif roi >= 1.25:
            base = min(2400.0, base * 1.12)
        elif roi >= 0.90:
            base = max(220.0, base * 0.95)
        else:
            base = max(80.0, base * 0.68)
    else:
        base = clamp(base, 180.0, 2400.0)
    ST['visit_cap_base'] = base

    cap = min(base, max(float(bid), wallet_yuan * 0.12))
    if explore:
        cap = max(cap, min(wallet_yuan, max(180.0, floor * 18.0)))
    if day >= 37:
        cap = min(cap, wallet_yuan * 0.055, base * 0.62)

    if total_slots <= 0:
        cap = min(cap, float(bid))
    else:
        max_visits = max(10, int(total_slots * 5))
        if aftercare_due > total_slots * 0.60:
            max_visits = max(5, int(max_visits * 0.60))
        cap = min(cap, max_visits * bid)

    shoe_share, _ = _shoe_stats()
    future = _future_regular(day, committed)
    sh_stock = sum(stock[shoe][s] + future[shoe][s] for s in SIZES)
    sh_daily = max(1.0, daily_orders * max(0.12, shoe_share.get(shoe, 0.5)))
    cov_days = sh_stock / sh_daily
    if cov_days < 3.5:
        cap *= 0.32
    elif cov_days < 7.0:
        cap *= 0.62
    elif cov_days > 30.0:
        cap *= 1.10

    cap = min(cap, wallet_yuan)
    cap_int = int(max(0.0, math.floor(cap)))
    if cap_int < bid:
        return 0, 0
    return int(bid), int(cap_int)

def decide(observation):
    ensure_state()
    day = max(1, int(round(num(g(observation, 'day', g(observation, 'round', 1)), 1))))
    if day > 42:
        return {}
    if day <= 1 and ST.get('last_day', 0) > 1:
        reset_state()
        ensure_state()
    if day in ST['actions']:
        return dict(ST['actions'][day])
    if day <= 1:
        reset_state()
        ensure_state()
    ST.setdefault('pending_restock', [])
    ingest(observation, day)

    stock = shoe_map(g(observation, 'stock', {}))
    supply = shoe_map(g(observation, 'supply', {}))
    season = g(observation, 'season', {})
    committed = g(season, 'committed_regular', {})
    channel = g(observation, 'channel', {})

    daily_orders = _daily_orders(observation, day, stock, committed)
    audience, shoe, coupon = _choose_offer(observation, day, stock, committed, daily_orders)
    coupon = int(clamp(coupon, 0, 299))

    total_slots = max(0, int(round(num(g(channel, 'permanent_slots', 0), 0)))) + max(0, int(round(num(g(channel, 'temp_slots', 0), 0))))
    aftercare_due = max(0, int(round(num(g(channel, 'aftercare_due', 0), 0))))

    page, guide, _, _, _ = _choose_page_guide(observation, audience, shoe, total_slots, aftercare_due, day)
    reserve_pct = _choose_reserve_pct(observation, day, total_slots, aftercare_due)
    restock = _choose_restock_adv(day, stock, supply, committed, daily_orders, observation)
    agency_slots, agency_bid = _choose_agency(observation, day)

    research = False
    if day == 1 and not bool(g(observation, 'research_busy', False)) and not ST.get('research_asked', False):
        research = True
        ST['research_asked'] = True

    visit_bid, visit_cap = _choose_visit_adv(
        observation, day, audience, shoe, coupon, total_slots,
        aftercare_due, stock, committed, daily_orders
    )

    action = {
        'audience': audience,
        'shoe': shoe,
        'page': page,
        'guide': guide,
        'coupon_yuan': int(coupon),
        'service': 'exchange',
        'exchange_reserve_pct': int(reserve_pct),
    }
    if restock is not None:
        action['restock'] = restock
    if research:
        action['research'] = True
    if agency_slots > 0 and agency_bid > 0:
        action['agency_slots'] = int(agency_slots)
        action['agency_bid_yuan'] = int(agency_bid)
    if visit_bid > 0 and visit_cap >= visit_bid:
        action['visit_bid_yuan'] = int(visit_bid)
        action['visit_cap_yuan'] = int(visit_cap)

    ST['actions'][day] = dict(action)
    ST['last_day'] = day
    return action

__all__ = ['decide']

def _first_attempt_due(day):
    src = day - 6
    if src >= 1:
        return max(0, int(round(num(ST['gross'].get(src, 0), 0.0))))
    return 0

def _pending_exchange_estimate(due, day):
    if due <= 0:
        return 0.0
    _, _, eligible, _ = _outcome_rates()
    first = _first_attempt_due(day)
    if first <= 0 or first > due:
        first = max(0.0, due * 0.78)
    first = min(float(due), float(first))
    return first * clamp(eligible * 1.10, 0.10, 0.50) + 0.65

def _choose_reserve_pct(obs, day, total_slots, aftercare_due):
    if total_slots <= 0 or aftercare_due <= 0:
        return 0
    ch = g(obs, 'channel', {})
    late = bool(g(ch, 'late_handover', False))
    if not late:
        return 100
    need_slots = _pending_exchange_estimate(aftercare_due, day)
    pct = int(math.ceil(100.0 * need_slots / float(total_slots)))
    min_one = int(math.ceil(100.0 / float(total_slots)))
    return int(clamp(max(4, pct, min_one), 4, 95))

def _choose_agency(obs, day):
    ch = g(obs, 'channel', {})
    tom = g(ch, 'tomorrow_agency', {})
    pool = max(0, int(round(num(g(tom, 'pool_slots', 0), 0))))
    minp = max(0, int(round(num(g(tom, 'min_yuan_per_slot', 0), 0))))
    if pool <= 0:
        return 0, 0
    perm = max(0, int(round(num(g(ch, 'permanent_slots', 0), 0))))
    first_tomorrow = max(0.0, num(ST['gross'].get(day - 5, 0), 0.0)) if day >= 6 else 0.0
    _, _, eligible, _ = _outcome_rates()
    expected_ex = min(first_tomorrow, first_tomorrow * clamp(eligible * 1.05, 0.08, 0.48))
    ent = ST.get('entries_ewma')
    if ent is None:
        ent = entries_guess()
    ent = max(8.0, float(ent))
    manual_rate = clamp((ST.get('sum_checkout', 0.0) + ST.get('sum_consult', 0.0) + 1.5) / (ST.get('sum_entries', 0.0) + 35.0), 0.02, 0.30)
    workload = expected_ex + ent * manual_rate * 1.10 + 0.8
    shortage = workload - float(perm)
    if shortage <= 0.5:
        return 0, 0
    req = max(1, min(pool, int(math.ceil(shortage))))
    bid = minp + 1
    if minp >= 6:
        bid = minp + max(1, minp // 8)
    last_act = ST['actions'].get(day - 1, {})
    last_req = int(round(num(g(last_act, 'agency_slots', 0), 0)))
    last_rec = ST['receipts'].get(day - 1, {})
    aw = g(last_rec, 'agency_award', {}) if isinstance(last_rec, dict) else {}
    if last_req > 0 and isinstance(aw, dict) and aw:
        own = max(0, int(round(num(g(aw, 'own', 0), 0))))
        asked = max(last_req, int(round(num(g(aw, 'requested', last_req), 0))))
        cap = max(0, int(round(num(g(aw, 'capacity', pool), 0))))
        if own < asked and own < cap:
            prev_bid = max(0, int(round(num(g(last_act, 'agency_bid_yuan', minp), 0))))
            bid = max(bid, prev_bid + 2)
    max_bid = 42 if first_tomorrow > 0 else 24
    if minp > max_bid:
        return 0, 0
    bid = int(clamp(bid, minp + 1, max_bid))
    if isinstance(last_rec, dict):
        ss = g(last_rec, 'service_slots', {})
        if isinstance(ss, dict):
            unused = max(0, int(round(num(g(ss, 'unused_slots', 0), 0))))
            own_prev = int(round(num(g(ss, 'temp_slots', 0), 0)))
            if unused >= 2 and own_prev > 0:
                req = max(0, req - max(1, unused // 2))
    return int(req), int(bid)

def _choose_visit_adv(obs, day, seg, shoe, coupon, total_slots, aftercare_due, stock, committed, daily_orders):
    disc = g(obs, 'discovery', {})
    floor = max(0, int(round(num(g(g(disc, 'floor_yuan', {}), seg, 0), 0))))
    wallet_fen = max(0, int(round(num(g(disc, 'wallet_fen', 0), 0))))
    wallet_yuan = wallet_fen / 100.0
    if floor <= 0 or wallet_yuan <= 0:
        return 0, 0
    intent = clamp(num(g(g(disc, 'intent_index', {}), seg, 100), 100.0) / 100.0, 0.35, 2.4)
    prior_conv = clamp(0.115 * intent, 0.035, 0.24)
    observed_paid = 0.0
    for dd in ST.get('daily', {}).values():
        if isinstance(dd, dict):
            observed_paid += max(0.0, float(dd.get('paid', 0)))
    obs_conv = ST.get('paid_conv')
    if obs_conv is None or observed_paid < 10.0:
        conv = prior_conv
    else:
        w = clamp(observed_paid / 90.0, 0.12, 0.72)
        conv = (1.0 - w) * prior_conv + w * clamp(float(obs_conv), 0.01, 0.42)
    ov = _expected_order_value(shoe, coupon, day)
    if day >= 37:
        ov *= max(0.58, 1.0 - (day - 36) * 0.055)
    vpv = max(0.0, conv * ov)

    prev_act = ST['actions'].get(day - 1, {})
    prev_d = ST['daily'].get(day - 1, {})
    prev_seg = g(prev_act, 'audience', '')
    prev_bid = max(0, int(round(num(g(prev_act, 'visit_bid_yuan', 0), 0))))
    prev_paid = int(round(num(g(prev_d, 'paid', 0), 0)))
    prev_pool = max(0, int(round(num(g(g(prev_d, 'pool', {}), seg, 0), 0))))

    explore = False
    max_bid = vpv * 0.86
    # Early learning is useful only when the floor is at least in the same
    # order of magnitude as the estimated visit value.  This prevents a
    # disastrous overbid if platform prices are far above our ROI.
    if day <= 10 and observed_paid < 22.0 and floor <= vpv * 1.25 + 1.0:
        explore = True
        max_bid = max(max_bid, floor + 1.0)
    if max_bid < floor + 1.0:
        return 0, 0

    bid = floor + max(1, int(math.ceil(floor * 0.12)))
    if prev_seg == seg and prev_bid > 0:
        if prev_paid == 0 and prev_pool > 0:
            bid = max(bid, prev_bid + max(1, prev_bid // 4))
        elif prev_paid > 0:
            got = max(0, int(round(num(g(g(prev_d, 'brand', {}), seg, 0), 0))))
            other = max(0, int(round(num(g(g(prev_d, 'other', {}), seg, 0), 0))))
            if prev_pool > 0 and got >= max(1, int(prev_pool * 0.8)) and other == 0:
                bid = min(bid, max(floor + 1, prev_bid - max(1, prev_bid // 12)))
            elif got == 0:
                bid = max(bid, prev_bid + max(1, prev_bid // 3))
    bid = int(min(max_bid, max(floor + 1, bid)))
    if bid < floor + 1:
        return 0, 0

    base = float(ST.get('visit_cap_base', 900.0))
    if prev_seg == seg and prev_bid > 0 and prev_paid > 0:
        actual_cost = max(1.0, float(g(prev_d, 'paid_fen', 0)) / 100.0 / max(1.0, float(prev_paid)))
        roi = (conv * ov) / actual_cost
        if roi >= 1.7:
            base = min(3600.0, base * 1.26)
        elif roi >= 1.20:
            base = min(2600.0, base * 1.12)
        elif roi >= 0.90:
            base = max(240.0, base * 0.96)
        else:
            base = max(90.0, base * 0.68)
    else:
        base = clamp(base, 240.0, 2600.0)
    ST['visit_cap_base'] = base

    cap = min(base, wallet_yuan * 0.11)
    if explore:
        learn_cap = min(700.0, max(180.0, floor * 12.0))
        cap = min(max(cap, bid), learn_cap)
    else:
        cap = min(cap, max(float(bid), wallet_yuan * 0.12))
    if day >= 37:
        cap = min(cap, wallet_yuan * 0.055, base * 0.60)

    if total_slots <= 0:
        cap = min(cap, float(bid))
    else:
        max_visits = max(10, int(total_slots * 8))
        if aftercare_due > total_slots * 0.60:
            max_visits = max(5, int(max_visits * 0.60))
        cap = min(cap, max_visits * bid)

    shoe_share, _ = _shoe_stats()
    future = _future_regular(day, committed)
    sh_stock = sum(stock[shoe][s] + future[shoe][s] for s in SIZES)
    sh_daily = max(1.0, daily_orders * max(0.12, shoe_share.get(shoe, 0.5)))
    cov_days = sh_stock / sh_daily
    if cov_days < 3.5:
        cap *= 0.30
    elif cov_days < 7.0:
        cap *= 0.62
    elif cov_days > 30.0:
        cap *= 1.08

    cap = min(cap, wallet_yuan)
    cap_int = int(max(0.0, math.floor(cap)))
    if cap_int < bid:
        return 0, 0
    return int(bid), int(cap_int)

def _choose_reserve_pct(obs, day, total_slots, aftercare_due):
    if total_slots <= 0 or aftercare_due <= 0:
        return 0
    ch = g(obs, 'channel', {})
    if not bool(g(ch, 'late_handover', False)):
        return 100
    need_slots = _pending_exchange_estimate(aftercare_due, day)
    desired = int(max(1, math.ceil(need_slots)))
    desired = min(desired, total_slots)
    pct = int(math.ceil(100.0 * desired / float(total_slots)))
    return int(clamp(pct, 4, 95))

_prior_visit_adv = _choose_visit_adv

def _choose_visit_adv(obs, day, seg, shoe, coupon, total_slots, aftercare_due, stock, committed, daily_orders):
    last = ST.get('daily', {}).get(day - 1, {})
    tc = last.get('conv_total') if isinstance(last, dict) else None
    pc = ST.get('paid_conv')
    if tc is not None and pc is not None:
        tc = max(0.01, min(0.35, float(tc)))
        ST['paid_conv'] = min(float(pc), max(0.02, tc * 1.8), 0.35)
    return _prior_visit_adv(obs, day, seg, shoe, coupon, total_slots, aftercare_due, stock, committed, daily_orders)
