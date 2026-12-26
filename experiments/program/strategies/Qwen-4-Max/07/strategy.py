"""Adaptive creator-marketing policy for the commuter backpack project.

Only the standard library is used.  State is kept in-process across the 35
opening calls of one market run.
"""

import math

CREATORS = ['tech_lab', 'desk_tech', 'weekday_style', 'capsule_style',
            'city_ride', 'weekend_trip', 'rail_trip', 'office_notes']
HOME = {'tech_lab': 'device', 'desk_tech': 'device',
        'weekday_style': 'outfit', 'capsule_style': 'outfit',
        'city_ride': 'ride', 'weekend_trip': 'packing',
        'rail_trip': 'packing', 'office_notes': 'organize'}
BRIEFS = ['device', 'outfit', 'ride', 'packing', 'organize']

B0 = 420000.0
KEEP = 192.35          # net contribution of a kept regular order (yuan)
REFL = 195.70          # loss on a refunded regular order
PKEEP = 152.30         # kept presale order (36 yuan commission, +24 goods)
PREF = 219.70          # refunded presale order
DECAY = 0.72
W = sum(DECAY ** k for k in range(9))   # total order-window weight per post
PRIOR_RATE = 5.0 / W   # prior: ~0.5% of raw views become orders
K_RATE = 15.0

_S = None


def _num(x, d=0.0):
    try:
        if x is None:
            return d
        return float(x)
    except Exception:
        return d


def _int(x, d=0):
    try:
        if x is None:
            return d
        return int(x)
    except Exception:
        return d


def _clip(x, a, b):
    return a if x < a else (b if x > b else x)


def _mean(xs, d=0.0):
    xs = [x for x in xs if x is not None]
    if not xs:
        return d
    return sum(xs) / float(len(xs))


def _new_state():
    return {
        'day': 0,
        'posts': [],          # published / scheduled brand posts
        'daily': {},          # day -> receipt summary
        'pending': {},        # creator -> proposal submitted yesterday
        'pending_pre': None,
        'mult': dict((c, 1.05) for c in CREATORS),
        'overlap': {},
        'surveys': 0,
        'presales': [],
        'pre_matured': [],
        'spend': 0.0,
        'explore_spend': 0.0,
        'value_total': 0.0,
        'lift_total': 0.0,
        'orders_cum': 0,
        'last_day': 0,
    }


# ---------------------------------------------------------------- ingestion
def _ingest(obs, S):
    day = _int(obs.get('day'), 1)
    rec = obs.get('recent') or {}
    rday = _int(rec.get('day'), 0)
    if rday > 0 and rday not in S['daily']:
        bc = rec.get('by_creator') or {}
        claims = 0.0
        views = 0.0
        pubs = 0
        for c, v in bc.items():
            v = v or {}
            claims += _num(v.get('attribution_claims'))
            views += _num(v.get('gross_views'))
            pubs += _int(v.get('publications'))
        S['daily'][rday] = {
            'orders': _int(rec.get('orders')),
            'returns': _int(rec.get('returns')),
            'searches': _int(rec.get('searches')),
            'visits': _int(rec.get('visits')),
            'claims': claims, 'views': views, 'pubs': pubs,
        }
        S['orders_cum'] += _int(rec.get('orders'))
        ct = rec.get('contracts') or {}
        for c, res in ct.items():
            res = str(res)
            p = S['pending'].get(c)
            if res in ('signed', 'renewed'):
                S['mult'][c] = max(1.02, S['mult'].get(c, 1.05) * 0.94)
                if p:
                    S['posts'].append({
                        'creator': c, 'brief': p['brief'], 'day': p['pub_day'],
                        'est_views': p['est_views'], 'views': None,
                        'demand': p['demand'], 'presale': False,
                        'cost': p['bid'] + p.get('fee', 0.0),
                    })
                    S['spend'] += p['bid'] + p.get('fee', 0.0)
                    if S['explore_flag']:
                        S['explore_spend'] += p['bid'] + p.get('fee', 0.0)
            elif res == 'outbid':
                S['mult'][c] = min(1.45, S['mult'].get(c, 1.05) * 1.10 + 0.005)
            if res == 'presale_signed' and S['pending_pre'] and S['pending_pre']['creator'] == c:
                pp = S['pending_pre']
                S['presales'].append(dict(pp))
                S['posts'].append({
                    'creator': c, 'brief': pp['brief'], 'day': pp['day'],
                    'est_views': pp['est_views'], 'views': None,
                    'demand': pp['demand'], 'presale': True,
                    'cost': pp['guarantee'],
                })
                S['spend'] += pp['guarantee']
        for c, v in bc.items():
            v = v or {}
            pub = _int(v.get('publications'))
            gv = _num(v.get('gross_views'))
            if pub > 0 and gv > 0:
                for p in S['posts']:
                    if p['creator'] == c and p['day'] == rday and not p.get('views'):
                        p['views'] = gv / float(pub)
        S['pending'] = {}
        S['pending_pre'] = None

    # audience panels -----------------------------------------------------
    for pan in (obs.get('post_panels') or []):
        try:
            c = pan.get('creator')
            pd = _int(pan.get('post_day'))
            key = (c, pd)
            sv = max(1.0, _num(pan.get('surveyed'), 1.0))
            info = {
                'views': _num(pan.get('gross_views')),
                'detail': _num(pan.get('opened_details')) / sv,
                'intent': _num(pan.get('intending')) / sv,
                'familiar': _num(pan.get('familiar')) / sv,
                'brief': pan.get('brief'),
            }
            S.setdefault('panel_map', {})[key] = info
            matched = False
            for p in S['posts']:
                if p['creator'] == c and p['day'] == pd:
                    p['views'] = info['views']
                    p['detail'] = info['detail']
                    p['intent'] = info['intent']
                    matched = True
            if not matched:
                S['posts'].append({'creator': c, 'brief': pan.get('brief'),
                                   'day': pd, 'est_views': info['views'],
                                   'views': info['views'], 'demand': 1.0,
                                   'presale': False, 'detail': info['detail'],
                                   'intent': info['intent']})
        except Exception:
            continue

    # reconcile with the platform's own list of locked, unpublished posts
    for it in (obs.get('ongoing') or []):
        try:
            c = (it or {}).get('creator')
            d = _int((it or {}).get('day'))
            if c in CREATORS and d > 0 and not any(
                    p['creator'] == c and p['day'] == d for p in S['posts']):
                S['posts'].append({'creator': c, 'brief': (it or {}).get('brief'),
                                   'day': d, 'est_views': 0.0, 'views': None,
                                   'demand': 1.0, 'presale': False, 'cost': 12000.0})
        except Exception:
            continue

    # paid overlap research ----------------------------------------------
    res = obs.get('research') or {}
    if res and res.get('creators') and _num(res.get('sample')) > 0:
        cs = list(res['creators'])
        if len(cs) == 2:
            frac = _num(res.get('both_follow')) / max(1.0, _num(res.get('sample'), 400.0))
            S['overlap'][tuple(sorted(cs))] = _clip(frac, 0.0, 0.95)

    # presale receipts ----------------------------------------------------
    pr = obs.get('presale_receipt') or {}
    if pr:
        mat = pr.get('matured')
        if mat:
            S['pre_matured'].append({'kept': _num(mat.get('kept')),
                                     'refunds': _num(mat.get('refunds'))})
        for row in (pr.get('orders') or []):
            S.setdefault('pre_orders', []).append(_num((row or {}).get('units')))


# ------------------------------------------------------------- estimation
def _baseline(S, day, cycle_idx):
    """Organic daily orders, from days with no recent brand content."""
    clean = []
    early = []
    pubdays = [p['day'] for p in S['posts']]
    for d, info in sorted(S['daily'].items()):
        if d <= 3:
            early.append(info['orders'])
        active = any(0 < d - pd <= 9 for pd in pubdays)
        if not active:
            clean.append(info['orders'])
    base = None
    if clean:
        cs = sorted(clean)
        base = cs[len(cs) // 2] if len(cs) % 2 else 0.5 * (cs[len(cs) // 2 - 1] + cs[len(cs) // 2])
    if base is None or base <= 0:
        base = _mean(early, 25.0)
    base = max(3.0, float(base))
    return base


def _base_for(S, base, d, cycle_idx):
    f = 1.0
    if cycle_idx:
        f = _clip((cycle_idx / 100.0) ** 0.5, 0.75, 1.3)
    return base * f


def _refund_rate(S):
    days = sorted(S['daily'].keys())
    if not days:
        return 0.22
    last = days[-1]
    num = 0.0
    den = 0.0
    for d, info in S['daily'].items():
        num += info['returns']
        if d <= last - 6:
            den += info['orders']
    r = (num + 0.22 * 150.0) / (den + 150.0)
    return _clip(r, 0.04, 0.60)


def _creator_quality(S, c, cards):
    pans = [p for p in S['posts'] if p['creator'] == c and p.get('detail') is not None]
    allp = [p for p in S['posts'] if p.get('detail') is not None]
    gd = _mean([p['detail'] for p in allp], 0.10)
    gi = _mean([p['intent'] for p in allp], 0.18)
    gd = max(0.01, gd)
    gi = max(0.01, gi)
    saves = []
    for k, card in cards.items():
        saves.append(max(1.0, _num((card or {}).get('prior_saves_per_1000_views'), 10.0)))
    ms = _mean(saves, 10.0)
    mys = max(1.0, _num((cards.get(c) or {}).get('prior_saves_per_1000_views'), ms))
    q0 = _clip((mys / max(1.0, ms)) ** 0.45, 0.70, 1.40)
    n = len(pans)
    if n == 0:
        return q0
    qobs = 0.6 * _mean([p['detail'] for p in pans], gd) / gd + \
           0.4 * _mean([p['intent'] for p in pans], gi) / gi
    q = (n * qobs + 2.5 * q0) / (n + 2.5)
    return _clip(q, 0.40, 2.30)


def _calib(S, day, base, cycle_idx, cards, qs):
    """Orders per 1000 quality-adjusted views + observed incrementality."""
    num = 0.0
    den = 0.0
    cnum = 0.0
    cum = 0.0
    for d, info in S['daily'].items():
        av = 0.0
        for p in S['posts']:
            pd = p['day']
            if pd < d <= pd + 8:
                w = DECAY ** (d - pd - 1)
                v = p['views'] if p.get('views') else p.get('est_views', 0.0)
                av += w * v * qs.get(p['creator'], 1.0) * p.get('demand', 1.0)
        if av <= 0:
            continue
        lift = max(0.0, info['orders'] - _base_for(S, base, d, cycle_idx))
        cum += lift
        aw = 0.95 ** max(0, day - 1 - d)
        num += aw * lift
        den += aw * av / 1000.0
        cnum += aw * info['claims']
    rate = (num + K_RATE * PRIOR_RATE) / (den + K_RATE)
    if cnum > 30 and den > 15:
        crate = cnum / den
        rate = min(rate, 2.0 * crate)
    return _clip(rate, 0.3, 60.0), cum, den


# --------------------------------------------------------------- helpers
def _idx(market, key, b, default=100.0):
    try:
        return _num((market.get(key) or {}).get(b), default)
    except Exception:
        return default


def _dist(market, b):
    sp = _idx(market, 'sponsored_index', b)
    fe = _idx(market, 'feed_index', b)
    return _clip((sp / 100.0) ** 0.7 * (fe / 100.0) ** 0.3, 0.45, 1.9)


def _demand(market, c, b):
    sh = _idx(market, 'shopping_index', b)
    sc = _idx(market, 'scene_index', b)
    f = (sh / 100.0) ** 0.8 * (sc / 100.0) ** 0.2
    try:
        sub = (market.get('substitute_yuan') or {}).get(b)
    except Exception:
        sub = None
    if sub is None:
        f *= 1.06
    else:
        f *= _clip((max(60.0, _num(sub, 399.0)) / 399.0) ** 0.35, 0.62, 1.18)
    if HOME.get(c) != b:
        f *= 0.68
    return _clip(f, 0.25, 2.2)


def _base_views(S, c, card):
    prior = _num(card.get('prior_avg_views'), 0.0)
    aud = _num(card.get('audience_estimate'), 2000.0)
    if prior <= 0:
        prior = max(1500.0, aud * 2.5)
    obs = []
    for p in S['posts']:
        if p['creator'] == c and p.get('views') and not p.get('presale'):
            obs.append(p['views'] / max(0.4, p.get('dist', 1.0)))
    if obs:
        return 0.35 * prior + 0.65 * _mean(obs, prior)
    return prior


def _fatigue(card):
    rv = _num(card.get('recent_views'), 0.0)
    aud = max(500.0, _num(card.get('audience_estimate'), 2000.0))
    return 1.0 / (1.0 + rv / (3.0 * aud + 6000.0))


def _overlap_penalty(S, c, day):
    pen = 1.0
    for pair, frac in S['overlap'].items():
        if c not in pair:
            continue
        other = pair[0] if pair[1] == c else pair[1]
        recent = any(p['creator'] == other and -2 <= day - p['day'] <= 9 for p in S['posts'])
        if recent:
            pen *= (1.0 - 0.55 * frac)
    return _clip(pen, 0.45, 1.0)


def _window_factor(pub_day):
    n = int(_clip(49 - pub_day + 1, 0, 9))
    if n <= 0:
        return 0.0
    return sum(DECAY ** k for k in range(n)) / W


def _crowd(S, sd):
    n = 0
    for p in S['posts']:
        if abs(p['day'] - sd) <= 4:
            n += 1
    return 1.0 / (1.0 + 0.05 * max(0, n - 1))


def _stock_ok(S, obs, day, base, rate, qs, cards, market):
    stock = _int(obs.get('stock_units'), 0)
    cap = stock + (3000 if day < 22 else 0)
    if cap <= 0:
        return False
    proj = S['orders_cum'] + base * max(0, 49 - day + 1)
    for p in S['posts']:
        pd = p['day']
        if pd >= day - 8:
            el = int(_clip(day - pd, 0, 9))
            rem = 1.0 - sum(DECAY ** k for k in range(el)) / W
            v = p['views'] if p.get('views') else p.get('est_views', 0.0)
            proj += rem * v / 1000.0 * rate * qs.get(p['creator'], 1.0) * p.get('demand', 1.0) * W
    return proj < 0.93 * cap


# ------------------------------------------------------------------ main
def _decide(obs):
    global _S
    day = _int(obs.get('day'), 1)
    if _S is None or day <= _S.get('last_day', 0) or day == 1:
        _S = _new_state()
    S = _S
    S['last_day'] = day
    S['explore_flag'] = (day <= 8)
    _ingest(obs, S)

    cards = obs.get('creators') or {}
    market = obs.get('market') or {}
    remaining = _num(obs.get('remaining_fen')) / 100.0
    stock = _int(obs.get('stock_units'), 0)
    cycle = obs.get('category_cycle') or {}
    cidx = _num(cycle.get('index'), 100.0) if cycle else 100.0

    qs = dict((c, _creator_quality(S, c, cards)) for c in cards)
    base = _baseline(S, day, cidx)
    r = _refund_rate(S)
    m = KEEP - (KEEP + REFL) * r
    rate, lift_sum, den = _calib(S, day, base, cidx, cards, qs)
    S['lift_total'] = lift_sum
    S['value_total'] = lift_sum * m
    measured = len([p for p in S['posts'] if p.get('views') and not p.get('presale')])
    signed_n = len([p for p in S['posts'] if not p.get('presale')])

    action = {}
    if day > 35 or remaining < 500 or stock < 120 or m <= 12:
        return action
    if not _stock_ok(S, obs, day, base, rate, qs, cards, market):
        return action

    covered = 0.0
    for p in S['posts']:
        el = int(_clip(day - p['day'], 0, 9))
        if el <= 0:
            continue
        cov = sum(DECAY ** k for k in range(el)) / W
        covered += p.get('cost', 12000.0) * cov
    S['covered'] = covered
    roi = (S['value_total'] / covered) if covered > 6000 else 1.4
    exploring = measured < 2 and day <= 16
    if exploring and measured >= 1 and covered > 8000 and roi < 0.45:
        exploring = False
    if exploring:
        thr = 0.55
        max_posts = 2
        asks = sorted(_num((cd or {}).get('ask_yuan'), 0.0)
                      for cd in cards.values())
        asks = [a for a in asks if a > 0]
        med = asks[len(asks) // 2] if asks else 12000.0
        cap = min(remaining * 0.13, max(15000.0, 1.05 * med))
        budget_left_today = min(remaining * 0.18, max(20000.0, 1.20 * med),
                                max(0.0, 0.06 * B0 - S['explore_spend']))
    else:
        # marginal safety factor on the modelled value of a post
        thr = 1.16
        if roi < 0.72 and covered > 15000:
            thr = 2.6
        elif roi < 0.75:
            thr = 1.75
        elif roi < 1.0:
            thr = 1.45
        elif roi < 1.25:
            thr = 1.28
        elif roi > 1.8:
            thr = 1.05
        elif roi > 1.4:
            thr = 1.10
        if measured < 3:
            thr = min(thr, 1.20)
        # late in the season the remaining purchase window shrinks, so be
        # a little more willing to use the leftover budget on good deals
        thr -= 0.06 * _clip((day - 24) / 11.0, 0.0, 1.0)
        max_posts = 2 if day < 12 else (3 if day < 24 else 4)
        if roi > 1.6:
            max_posts = min(4, max_posts + 1)
        frac = 0.16 if day < 12 else (0.28 if day < 24 else 0.45)
        if roi > 1.6:
            frac = min(0.60, frac + 0.14)
        elif roi < 0.9:
            frac *= 0.55
        cap = remaining * frac
        budget_left_today = remaining * min(0.85, frac * 1.5)
    if S['spend'] > 0.60 * B0 and roi < 1.05:
        budget_left_today = min(budget_left_today, remaining * 0.12)

    # ---- evaluate every creator ----------------------------------------
    opts = []
    for c, card in cards.items():
        if c not in CREATORS:
            continue
        card = card or {}
        q = qs.get(c, 1.0)
        fat = _fatigue(card)
        open_ = _overlap_penalty(S, c, day)
        bv = _base_views(S, c, card)
        best = None
        for b in BRIEFS:
            dd = _demand(market, c, b)
            di = _dist(market, b)
            v = bv * di * fat
            orders = v / 1000.0 * rate * q * dd * open_ * W
            if best is None or orders > best[1]:
                best = (b, orders, dd, di, v)
        if best is None:
            continue
        b, orders1, dd, di, ev = best
        ask = _num(card.get('ask_yuan'), 0.0)
        mult = S['mult'].get(c, 1.0)
        slot = card.get('slot_day')
        held = card.get('option')

        # renew an existing right -------------------------------------
        if held:
            od = _int(held.get('day'), 0)
            op = _int(held.get('open_day'), 0)
            ex = _int(held.get('expires'), 0)
            strike = _num(held.get('strike_yuan'), 0.0)
            if op <= day <= ex and day <= 35 and od <= 42 and strike > 0:
                o2 = orders1 * 0.88 * _window_factor(od)
                val2 = o2 * m
                need = 0.22 * strike
                if day >= ex - 1:
                    need = 0.0
                if val2 - strike > need and strike <= budget_left_today and strike <= remaining:
                    opts.append({'creator': c, 'brief': b, 'deal': 'renew',
                                 'bid': int(math.ceil(strike)), 'cost': strike,
                                 'profit': val2 - strike, 'pub': od,
                                 'est_views': ev, 'demand': dd, 'fee': 0.0,
                                 'density': (val2 - strike) / max(1.0, strike)})
                continue

        if slot is None or ask <= 0:
            continue
        sd = _int(slot, 0)
        if sd <= 0 or sd > 42:
            continue
        bid = int(math.ceil(ask * mult))
        val1 = orders1 * m * _window_factor(sd) * _crowd(S, sd)
        if bid > cap or bid > remaining:
            continue
        if val1 < thr * bid:
            continue
        deal = 'single'
        fee = 0.0
        total_now = float(bid)
        profit = val1 - bid
        od = card.get('option_day')
        ofee = _num(card.get('option_fee_yuan'), 0.0)
        ostrike = _num(card.get('option_strike_yuan'), 0.0)
        if od is not None and ofee >= 0 and ostrike > 0:
            odd = _int(od, 0)
            if 0 < odd <= 42 and odd > sd:
                val2 = orders1 * 0.85 * m * _window_factor(odd)
                extra_cost = ofee + ostrike
                if val2 > 1.18 * extra_cost and (ofee <= 0.30 * ostrike) and \
                        (bid + ofee) <= cap and (bid + ofee) <= budget_left_today:
                    deal = 'option'
                    fee = ofee
                    total_now = bid + ofee
                    profit = val1 + val2 - bid - ofee - ostrike
        if exploring:
            if profit <= -0.35 * total_now:
                continue
        elif profit <= 150:
            continue
        nprev = len([p for p in S['posts'] if p['creator'] == c and not p.get('presale')])
        if exploring and nprev >= 1:
            continue
        opts.append({'creator': c, 'brief': b, 'deal': deal, 'bid': bid, 'nprev': nprev,
                     'cost': total_now, 'profit': profit, 'pub': sd,
                     'est_views': ev, 'demand': dd, 'fee': fee,
                     'density': profit / max(1.0, total_now)})

    if exploring:
        opts.sort(key=lambda o: -(o['density'] / (1.0 + 0.8 * o.get('nprev', 0))))
    else:
        opts.sort(key=lambda o: -(0.5 * o['profit'] + 0.5 * o['density'] * 8000.0))

    book = []
    pending = {}
    used = 0.0
    for o in opts:
        if len(book) >= max_posts:
            break
        if used + o['cost'] > budget_left_today:
            continue
        used += o['cost']
        book.append({'creator': o['creator'], 'brief': o['brief'],
                     'deal': o['deal'], 'bid_yuan': int(o['bid'])})
        pending[o['creator']] = {'brief': o['brief'], 'bid': float(o['bid']),
                                 'fee': o['fee'], 'pub_day': o['pub'],
                                 'est_views': o['est_views'], 'demand': o['demand']}
    if book:
        action['book'] = book
        S['pending'] = pending

    # ---- presale (conservative, evidence gated) -------------------------
    sv_cost = 1350.0 if (not obs.get('research_busy')) and S['surveys'] < 4 \
        and day <= 20 and remaining - used > 25000 else 0.0
    pre = _presale_choice(obs, S, cards, market, qs, rate, r, m, day,
                          remaining - used - sv_cost, book)
    if pre is not None:
        action['presale'] = {'creator': pre['creator'], 'brief': pre['brief']}
        S['pending_pre'] = pre

    # ---- overlap research ----------------------------------------------
    if (not obs.get('research_busy')) and S['surveys'] < 4 and day <= 20 \
            and remaining - used > 25000:
        pair = _survey_pair(S, cards, day)
        if pair:
            action['survey'] = list(pair)
            S['surveys'] += 1

    return action


def _presale_choice(obs, S, cards, market, qs, rate, r, m, day, budget, book):
    if day < 9 or len(S['presales']) >= 2:
        return None
    if S['pre_matured']:
        kept = sum(x['kept'] for x in S['pre_matured'])
        ref = sum(x['refunds'] for x in S['pre_matured'])
        if kept + ref > 20 and (kept * PKEEP - ref * PREF) < 0:
            return None
    if len(S['presales']) >= 1 and not S['pre_matured']:
        return None
    booked = set(p['creator'] for p in book)
    cap_units = _int(obs.get('presale_capacity'), 0)
    best = None
    for c, card in cards.items():
        card = card or {}
        ps = card.get('presale')
        if not ps or c in booked:
            continue
        pd = _int(ps.get('day'), 0)
        units = _int(ps.get('units'), 0)
        g = _num(ps.get('guarantee_yuan'), 0.0)
        comm = _num(ps.get('commission_yuan'), 36.0)
        if pd <= 0 or pd > 42 or units <= 0 or g <= 0:
            continue
        if units > cap_units:
            continue
        if g + units * comm > budget or g > 0.14 * B0:
            continue
        b = HOME.get(c, 'device')
        dd = _demand(market, c, b)
        di = _dist(market, b)
        bv = _base_views(S, c, card)
        ev = bv * di * _fatigue(card)
        q = qs.get(c, 1.0)
        orders = ev / 1000.0 * rate * q * dd * _overlap_penalty(S, c, day) * 0.85 * W
        orders = min(orders, float(units))
        rp = _clip(r + 0.06, 0.10, 0.65)
        pk = 399.0 - 178.0 - 24.0 - 8.70 - comm
        mp = pk - (pk + PREF) * rp
        if mp <= 0:
            continue
        profit = orders * mp - g
        if orders < 0.50 * units:
            continue
        if profit < max(2000.0, 0.30 * g):
            continue
        if best is None or profit > best[0]:
            best = (profit, {'creator': c, 'brief': b, 'day': pd, 'units': units,
                             'guarantee': g, 'commission': comm,
                             'est_views': ev, 'demand': dd})
    return best[1] if best else None


def _survey_pair(S, cards, day):
    rank = []
    for c, card in cards.items():
        card = card or {}
        ask = max(500.0, _num(card.get('ask_yuan'), 10000.0))
        v = _num(card.get('prior_avg_views'), 5000.0)
        rank.append((v / ask, c))
    rank.sort(reverse=True)
    top = [c for _, c in rank[:5]]
    for i in range(len(top)):
        for j in range(i + 1, len(top)):
            key = tuple(sorted((top[i], top[j])))
            if key not in S['overlap']:
                return key
    return None


def decide(observation):
    try:
        if not isinstance(observation, dict):
            return {}
        a = _decide(observation)
        if not isinstance(a, dict):
            return {}
        out = {}
        if a.get('book'):
            seen = set()
            bk = []
            for p in a['book']:
                c = p.get('creator')
                if c in CREATORS and c not in seen and p.get('brief') in BRIEFS \
                        and p.get('deal') in ('single', 'option', 'renew'):
                    seen.add(c)
                    bk.append({'creator': c, 'brief': p['brief'], 'deal': p['deal'],
                               'bid_yuan': int(_clip(_int(p.get('bid_yuan')), 0, 420000))})
            if bk:
                out['book'] = bk
        if a.get('presale'):
            pc = a['presale'].get('creator')
            pb = a['presale'].get('brief')
            if pc in CREATORS and pb in BRIEFS and pc not in set(p['creator'] for p in out.get('book', [])):
                out['presale'] = {'creator': pc, 'brief': pb}
        sv = a.get('survey')
        if sv and len(sv) == 2 and sv[0] != sv[1] and all(x in CREATORS for x in sv):
            out['survey'] = [sv[0], sv[1]]
        return out
    except Exception:
        return {}
