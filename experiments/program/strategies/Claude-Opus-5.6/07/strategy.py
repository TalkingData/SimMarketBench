# -*- coding: utf-8 -*-
'''Commuter backpack creator collaboration strategy. Standard library only.'''
import json
import math

# Economics in fen (1 yuan = 100 fen).
PRICE = 39900
BASE_GOODS = 17800
DISPATCH = 870
BASE_COST = BASE_GOODS + DISPATCH
PLATFORM_COMM = 1995
REVERSE_FEE = 900
KEPT_NET = PRICE - BASE_COST - PLATFORM_COMM
REFUND_LOSS = BASE_COST + REVERSE_FEE
PRESALE_CUSTOM = 2400
PRESALE_GOODS_COST = BASE_COST + PRESALE_CUSTOM
PRESALE_COMM = 3600
PRESALE_KEPT_NET = PRICE - PRESALE_GOODS_COST - PRESALE_COMM
PRESALE_REFUND_LOSS = PRESALE_GOODS_COST + REVERSE_FEE
DEFAULT_REFUND = 0.22
DEFAULT_ORDER_RATE = 8.0
DEFAULT_VIEWS = 18000.0
INCREMENTAL = 0.85
SURVEY_FEE = 1350 * 100

VALID_CREATORS = (
    'tech_lab', 'desk_tech', 'weekday_style', 'capsule_style',
    'city_ride', 'weekend_trip', 'rail_trip', 'office_notes'
)
VALID_BRIEFS = ('device', 'outfit', 'ride', 'packing', 'organize')

CATEGORY_BRIEF = {
    'tech_lab': {'device': 1.18, 'outfit': 0.82, 'ride': 0.78, 'packing': 0.94, 'organize': 0.92},
    'desk_tech': {'device': 1.16, 'outfit': 0.80, 'ride': 0.78, 'packing': 0.92, 'organize': 0.94},
    'weekday_style': {'device': 0.78, 'outfit': 1.18, 'ride': 0.80, 'packing': 0.96, 'organize': 1.02},
    'capsule_style': {'device': 0.76, 'outfit': 1.16, 'ride': 0.78, 'packing': 0.98, 'organize': 1.00},
    'city_ride': {'device': 0.86, 'outfit': 0.92, 'ride': 1.22, 'packing': 0.90, 'organize': 0.84},
    'weekend_trip': {'device': 0.86, 'outfit': 0.92, 'ride': 0.88, 'packing': 1.22, 'organize': 0.82},
    'rail_trip': {'device': 0.84, 'outfit': 0.90, 'ride': 0.88, 'packing': 1.18, 'organize': 0.86},
    'office_notes': {'device': 0.92, 'outfit': 1.04, 'ride': 0.74, 'packing': 0.84, 'organize': 1.22},
}

CATEGORY_GROUP = {
    'tech_lab': 'tech', 'desk_tech': 'tech',
    'weekday_style': 'outfit', 'capsule_style': 'outfit',
    'city_ride': 'ride',
    'weekend_trip': 'trip', 'rail_trip': 'trip',
    'office_notes': 'office',
}


def _new_state():
    return {
        'initialized': False,
        'last_day': 0,
        'initial_budget_fen': 42000000,
        'order_rate': DEFAULT_ORDER_RATE,
        'refund_rate': DEFAULT_REFUND,
        'view_factor': 1.0,
        'comparison_factor': 1.0,
        'cycle_factor': 1.0,
        'creator_obs': {},
        'brief_panel': {},
        'bid_mult': {},
        'last_book': {},
        'orders_by_day': {},
        'returns_by_day': {},
        'natural_orders': 0.0,
        'natural_days': 0,
        'published_history': [],
        'overlap': {},
        'seen_panels': set(),
        'seen_research': set(),
        'surveys_done': 0,
        'total_signed': 0,
        'last_action': {},
    }


_STATE = _new_state()


def _f(x, default=0.0):
    try:
        if x is None:
            return default
        return float(x)
    except Exception:
        return default


def _i(x, default=0):
    try:
        if x is None:
            return default
        return int(x)
    except Exception:
        return default


def _g(d, *keys, default=None):
    cur = d
    for k in keys:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(k, default)
        if cur is None:
            return default
    return cur


def _clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _cobs(c):
    return _STATE['creator_obs'].setdefault(c, {
        'rates': [], 'view_ratios': [], 'panel': None, 'last_day': -99
    })


def _net_per_order(refund):
    r = _clamp(refund, 0.02, 0.65)
    return (1.0 - r) * KEPT_NET - r * REFUND_LOSS


def _net_per_presale_order(refund):
    r = _clamp(refund, 0.02, 0.65)
    return (1.0 - r) * PRESALE_KEPT_NET - r * PRESALE_REFUND_LOSS


def _update_state(obs):
    day = _i(obs.get('day'), 0)
    if not _STATE['initialized']:
        _STATE['initialized'] = True
        _STATE['initial_budget_fen'] = _i(obs.get('remaining_fen'), 42000000)
    _STATE['last_day'] = day
    _STATE.setdefault('expected_posts', {})

    recent = obs.get('recent') if isinstance(obs.get('recent'), dict) else {}
    creators = obs.get('creators') if isinstance(obs.get('creators'), dict) else {}

    # Contracts tell us whether our bid was competitive.
    contracts = recent.get('contracts') if isinstance(recent.get('contracts'), dict) else {}
    for c, res in contracts.items():
        if c not in VALID_CREATORS:
            continue
        cur = _f(_STATE['bid_mult'].get(c, 1.0), 1.0)
        if res == 'outbid':
            cur = min(1.38, cur * 1.12)
        elif res in ('signed', 'renewed'):
            cur = max(1.0, cur * 0.98)
        _STATE['bid_mult'][c] = cur
        if res in ('signed', 'renewed'):
            _STATE['total_signed'] += 1

    # Daily order / return calibration. Returns arrive six days after order.
    orders = _f(recent.get('orders'), 0.0)
    returns = _f(recent.get('returns'), 0.0)
    if orders >= 0:
        _STATE['orders_by_day'][max(0, day - 1)] = orders
    if returns > 0:
        _STATE['returns_by_day'][max(0, day - 1)] = returns
    od = day - 1 - 6
    if od in _STATE['orders_by_day'] and _STATE['orders_by_day'][od] > 0 and returns > 0:
        rr = _clamp(returns / _STATE['orders_by_day'][od], 0.02, 0.65)
        _STATE['refund_rate'] = 0.82 * _STATE['refund_rate'] + 0.18 * rr

    # Creator-level publication and claim data.
    by_creator = recent.get('by_creator') if isinstance(recent.get('by_creator'), dict) else {}
    yesterday_views = 0.0
    yesterday_pubs = 0
    yesterday_claims = 0.0
    for c, rec in by_creator.items():
        if c not in VALID_CREATORS or not isinstance(rec, dict):
            continue
        co = _cobs(c)
        pubs = _i(rec.get('publications'), 0)
        gv = _f(rec.get('gross_views'), 0.0)
        claims = _f(rec.get('attribution_claims'), 0.0)
        yesterday_pubs += pubs
        yesterday_views += gv
        yesterday_claims += claims
        if pubs > 0 and gv > 0:
            co['last_pub_day'] = max(0, day - 1)
            co['last_views'] = gv
        if claims > 0:
            co['last_claims'] = claims
    # Attribution claims vs actual orders: claims can overlap, so we learn a
    # conservative incremental rate rather than trusting gross claims directly.
    if yesterday_views > 0 and yesterday_claims > 0:
        claim_rate = yesterday_claims / yesterday_views * 1000.0
        target = _clamp(claim_rate * 0.50, 0.8, 7.0)
        _STATE['order_rate'] = 0.70 * _STATE['order_rate'] + 0.30 * target
    # Actual daily orders provide a cleaner calibration when some days have no
    # publications (natural baseline) and other days do.
    if yesterday_pubs == 0 and orders > 0:
        _STATE['natural_orders'] = 0.80 * _STATE['natural_orders'] + 0.20 * orders
        _STATE['natural_days'] = _STATE.get('natural_days', 0) + 1
    elif yesterday_pubs > 0 and yesterday_views > 0 and _STATE.get('natural_orders', 0.0) > 0:
        inc_orders = max(0.0, orders - _STATE['natural_orders'])
        if inc_orders > 0:
            target = _clamp(inc_orders / yesterday_views * 1000.0, 0.6, 9.0)
            _STATE['order_rate'] = 0.70 * _STATE['order_rate'] + 0.30 * target

    # Post panels: actual views and survey intent calibrate future posts.
    panels = obs.get('post_panels') if isinstance(obs.get('post_panels'), list) else []
    for p in panels:
        if not isinstance(p, dict):
            continue
        c = p.get('creator')
        b = p.get('brief')
        if c not in VALID_CREATORS or b not in VALID_BRIEFS:
            continue
        key = (c, b, _i(p.get('post_day'), 0))
        if key in _STATE['seen_panels']:
            continue
        _STATE['seen_panels'].add(key)
        surveyed = max(1.0, _f(p.get('surveyed'), 0.0))
        intending = _f(p.get('intending'), 0.0) / surveyed
        familiar = _f(p.get('familiar'), 0.0) / surveyed
        details = _f(p.get('opened_details'), 0.0) / surveyed
        signal = 0.50 + 2.3 * intending + 1.5 * details + 0.35 * familiar
        signal = _clamp(signal, 0.50, 2.40)
        co = _cobs(c)
        old = co.get('panel_signal')
        co['panel_signal'] = signal if old is None else (0.60 * old + 0.40 * signal)
        oldb = _STATE['brief_panel'].get(b)
        _STATE['brief_panel'][b] = signal if oldb is None else (0.70 * oldb + 0.30 * signal)
        # View calibration against our recorded expectation at decision time.
        expected = _STATE['expected_posts'].get(key)
        gv = _f(p.get('gross_views'), 0.0)
        if expected and expected > 0 and gv > 0:
            ratio = _clamp(gv / expected, 0.35, 2.5)
            co.setdefault('view_ratios', []).append(ratio)
            co['view_ratios'] = co['view_ratios'][-6:]
            _STATE['view_factor'] = _clamp(0.86 * _STATE['view_factor'] + 0.14 * ratio, 0.60, 1.55)

    # Survey results: overlap informs whether two creators should be used together.
    r = obs.get('research')
    if isinstance(r, dict) and isinstance(r.get('creators'), list):
        cs = sorted([x for x in r.get('creators') if x in VALID_CREATORS])
        if len(cs) == 2:
            key = (cs[0], cs[1], _i(r.get('field_day'), 0))
            if key not in _STATE['seen_research']:
                _STATE['seen_research'].add(key)
                both = _f(r.get('both_follow'), 0.0) / max(1.0, _f(r.get('sample'), 400.0))
                _STATE['overlap'][(cs[0], cs[1])] = _clamp(both, 0.0, 1.0)
                _STATE['overlap'][(cs[1], cs[0])] = _clamp(both, 0.0, 1.0)
                _STATE['surveys_done'] += 1

    # Industry cycle and comparison panel.
    cc = obs.get('category_cycle')
    if isinstance(cc, dict):
        idx = _f(cc.get('index'), 100.0)
        _STATE['cycle_factor'] = _clamp(idx / 100.0, 0.86, 1.14)
    cp = obs.get('comparison_panel')
    if isinstance(cp, dict):
        sampled = _f(cp.get('sampled'), 0.0)
        if sampled > 0:
            brand = _f(cp.get('brand'), 0.0)
            substitute = _f(cp.get('substitute'), 0.0)
            wait = _f(cp.get('wait'), 0.0)
            # More brand purchases relative to substitutes means a healthier
            # conversion environment; this is a gentle, bounded adjustment.
            ratio = (brand + 1.0) / (substitute + wait + 1.0)
            factor = _clamp(0.88 + 0.12 * ratio, 0.88, 1.14)
            _STATE['comparison_factor'] = 0.85 * _STATE['comparison_factor'] + 0.15 * factor


def _creator_market_factor(obs, c, card, brief):
    market = obs.get('market') if isinstance(obs.get('market'), dict) else {}
    feed = _f(_g(market, 'feed_index', brief, default=100.0), 100.0)
    sponsored = _f(_g(market, 'sponsored_index', brief, default=100.0), 100.0)
    scene = _f(_g(market, 'scene_index', brief, default=100.0), 100.0)
    shopping = _f(_g(market, 'shopping_index', brief, default=100.0), 100.0)
    distribution = (0.55 * feed + 0.45 * sponsored) / 100.0
    demand = (0.50 * scene + 0.50 * shopping) / 100.0
    distribution = _clamp(distribution, 0.65, 1.45)
    demand = _clamp(demand, 0.70, 1.35)

    compat = CATEGORY_BRIEF.get(c, {}).get(brief, 1.0)
    cat = str(card.get('category') or '')
    if cat:
        low = cat.lower()
        if ('数码' in cat or 'tech' in low) and brief == 'device':
            compat *= 1.06
        elif ('穿搭' in cat or 'style' in low) and brief == 'outfit':
            compat *= 1.06
        elif ('骑行' in cat or 'ride' in low) and brief == 'ride':
            compat *= 1.06
        elif ('旅行' in cat or 'trip' in low) and brief == 'packing':
            compat *= 1.06
        elif ('职场' in cat or 'office' in low) and brief == 'organize':
            compat *= 1.06
    compat = _clamp(compat, 0.65, 1.35)

    co = _cobs(c)
    vr = 1.0
    ratios = co.get('view_ratios') or []
    if ratios:
        recent = ratios[-3:]
        vr = _clamp(sum(recent) / len(recent), 0.62, 1.50)

    # Audience size adds a small independent signal of reach.
    aud = max(1.0, _f(card.get('audience_estimate'), 3000.0))
    aud_factor = _clamp((aud / 3500.0) ** 0.10, 0.88, 1.12)

    return distribution, demand, compat, vr, aud_factor


def _expected_views(obs, c, card, brief):
    pav = _f(card.get('prior_avg_views'), 0.0)
    if pav <= 0:
        pav = DEFAULT_VIEWS
    distribution, demand, compat, vr, aud_factor = _creator_market_factor(obs, c, card, brief)
    # Distribution and content fit affect reach; demand has a smaller reach effect.
    view_mult = distribution * (0.82 + 0.18 * demand) * (0.80 + 0.20 * compat)
    view_mult *= vr * aud_factor * _STATE['view_factor'] * _STATE['cycle_factor']
    view_mult = _clamp(view_mult, 0.45, 2.8)
    return max(800.0, pav * view_mult)


def _expected_order_rate(obs, c, card, brief, views):
    market = obs.get('market') if isinstance(obs.get('market'), dict) else {}
    scene = _f(_g(market, 'scene_index', brief, default=100.0), 100.0)
    shopping = _f(_g(market, 'shopping_index', brief, default=100.0), 100.0)
    demand = (0.55 * shopping + 0.45 * scene) / 100.0
    demand_factor = _clamp(0.78 + 0.22 * demand, 0.82, 1.22)

    compat = CATEGORY_BRIEF.get(c, {}).get(brief, 1.0)
    compat_factor = _clamp(0.78 + 0.22 * compat, 0.86, 1.18)

    saves = _f(card.get('prior_saves_per_1000_views'), 8.0)
    save_factor = _clamp(0.86 + 0.14 * (saves / 8.0), 0.78, 1.24)

    co = _cobs(c)
    panel = co.get('panel_signal')
    panel_factor = 1.0 if panel is None else _clamp(0.72 + 0.28 * panel, 0.72, 1.32)
    bp = _STATE['brief_panel'].get(brief)
    brief_factor = 1.0 if bp is None else _clamp(0.80 + 0.20 * bp, 0.80, 1.25)

    sub = _g(market, 'substitute_yuan', brief, default=None)
    sub_factor = 1.0
    if isinstance(sub, (int, float)) and sub > 0:
        ratio = 399.0 / float(sub)
        sub_factor = _clamp(0.88 + 0.12 * ratio, 0.86, 1.14)

    rate = _STATE['order_rate'] * demand_factor * compat_factor * save_factor
    rate *= panel_factor * brief_factor * sub_factor * _STATE['comparison_factor']
    # Very large view posts often have lower conversion per view; mild mean
    # reversion keeps estimates realistic.
    if views > 50000:
        rate *= _clamp((50000.0 / views) ** 0.12, 0.82, 1.0)
    return _clamp(rate, 0.45, 10.0)


def _expected_net_fen(obs, c, card, brief, slot_day=None):
    views = _expected_views(obs, c, card, brief)
    rate = _expected_order_rate(obs, c, card, brief, views)
    orders = views * rate / 1000.0
    refund = _clamp(_STATE['refund_rate'], 0.03, 0.55)
    net = orders * _net_per_order(refund)
    # Saturation from an already-locked or recent same-creator post.
    sat = 1.0
    if slot_day is not None:
        for it in obs.get('ongoing') or []:
            if isinstance(it, dict) and it.get('creator') == c:
                try:
                    d = abs(int(it.get('day')) - int(slot_day))
                except Exception:
                    d = 99
                if d <= 7:
                    sat = min(sat, 0.62)
                elif d <= 14:
                    sat = min(sat, 0.80)
    co = _cobs(c)
    last = co.get('last_pub_day')
    if last is not None and slot_day is not None:
        d = abs(int(slot_day) - int(last))
        if d <= 7:
            sat = min(sat, 0.68)
        elif d <= 14:
            sat = min(sat, 0.84)
    return net * sat, views, rate, orders


def _stock_factor(obs):
    stock = max(0, _i(obs.get('stock_units'), 0))
    day = _i(obs.get('day'), 0)
    if day < 22:
        stock += 3000
    return _clamp(stock / 3200.0, 0.20, 1.0)


def _extra_calibration(obs):
    '''Use next-day gross_views (available before post panels) to calibrate reach.'''
    _STATE.setdefault('view_calibrated', set())
    _STATE.setdefault('expected_posts', {})
    day = _i(obs.get('day'), 0)
    recent = obs.get('recent') if isinstance(obs.get('recent'), dict) else {}
    by_creator = recent.get('by_creator') if isinstance(recent.get('by_creator'), dict) else {}
    for c, rec in by_creator.items():
        if c not in VALID_CREATORS or not isinstance(rec, dict):
            continue
        if _i(rec.get('publications'), 0) <= 0:
            continue
        gv = _f(rec.get('gross_views'), 0.0)
        if gv <= 0:
            continue
        post_day = day - 1
        key = None
        for k, ev in list(_STATE['expected_posts'].items()):
            if len(k) == 3 and k[0] == c and _i(k[2], -1) == post_day:
                key = k
                break
        if key is not None and key not in _STATE['view_calibrated']:
            ev = _f(_STATE['expected_posts'].get(key), 0.0)
            if ev > 0:
                ratio = _clamp(gv / ev, 0.35, 2.5)
                co = _cobs(c)
                co.setdefault('view_ratios', []).append(ratio)
                co['view_ratios'] = co['view_ratios'][-6:]
                _STATE['view_factor'] = _clamp(0.86 * _STATE['view_factor'] + 0.14 * ratio, 0.60, 1.55)
                _STATE['view_calibrated'].add(key)


def _confidence(obs):
    n_panels = len(_STATE.get('seen_panels') or [])
    n_cal = len(_STATE.get('view_calibrated') or [])
    n_claim_days = 0
    for k in (_STATE.get('orders_by_day') or {}):
        if k in (_STATE.get('returns_by_day') or {}) or True:
            n_claim_days += 1
    n = n_panels + n_cal
    conf = 0.0
    if n >= 1:
        conf += 0.28
    if n >= 2:
        conf += 0.22
    if n >= 4:
        conf += 0.20
    if _STATE.get('total_signed', 0) >= 1:
        conf += 0.10
    if _STATE.get('total_signed', 0) >= 3:
        conf += 0.10
    if n_claim_days >= 2:
        conf += 0.08
    return _clamp(conf, 0.0, 1.0)


def _reserved_option_fen(obs):
    '''Cash we intend to keep available for active option strikes.'''
    day = _i(obs.get('day'), 0)
    creators = obs.get('creators') if isinstance(obs.get('creators'), dict) else {}
    total = 0.0
    for c in VALID_CREATORS:
        card = creators.get(c)
        if not isinstance(card, dict):
            continue
        opt = card.get('option')
        if not isinstance(opt, dict):
            continue
        expires = _i(opt.get('expires'), -1)
        oday = _i(opt.get('day'), 999)
        if day <= expires and day <= 35 and oday <= 42:
            total += max(0, _i(opt.get('strike_yuan'), 0)) * 100.0
    return total


def _slot_taken(obs, c, slot_day):
    if slot_day is None:
        return True
    try:
        slot_day = int(slot_day)
    except Exception:
        return True
    for it in obs.get('ongoing') or []:
        if isinstance(it, dict) and it.get('creator') == c:
            try:
                if int(it.get('day')) == slot_day:
                    return True
            except Exception:
                pass
    return False


def _evaluate_candidate(obs, c, card, brief, slot_day, confidence):
    '''Return a candidate dict for one creator/brief, or None.'''
    try:
        slot_day = int(slot_day)
    except Exception:
        return None
    day = _i(obs.get('day'), 0)
    if slot_day <= day or slot_day > 42:
        return None
    if _slot_taken(obs, c, slot_day):
        return None
    ask = max(0, _i(card.get('ask_yuan'), 0))
    if ask <= 0:
        return None
    raw_net, views, rate, orders = _expected_net_fen(obs, c, card, brief, slot_day=slot_day)
    stock_f = _stock_factor(obs)
    net = raw_net * INCREMENTAL * stock_f
    ask_fen = ask * 100.0
    if net <= ask_fen:
        return None
    profit_at_ask = net - ask_fen
    min_margin = 0.02 + 0.05 * (1.0 - confidence)
    min_profit = max(30000.0, net * min_margin)
    if profit_at_ask < min_profit:
        return None
    max_bid_frac = 0.93 + 0.03 * confidence
    max_bid_fen = net * max_bid_frac
    if ask_fen > max_bid_fen:
        return None
    # Competition markup, adjusted by past outbid outcomes for this creator.
    bm = _f(_STATE['bid_mult'].get(c, 1.0), 1.0)
    markup = 0.07 + 0.04 * (1.0 - confidence) + 0.55 * max(0.0, bm - 1.0)
    markup = _clamp(markup, 0.0, 0.24)
    desired = ask_fen * (1.0 + markup)
    bid_fen = min(max(desired, ask_fen), max_bid_fen)
    if bid_fen < ask_fen:
        return None
    bid_yuan = int((bid_fen + 99.0) // 100.0)
    if bid_yuan * 100.0 > max_bid_fen:
        bid_yuan = int(max_bid_fen // 100.0)
    if bid_yuan < ask or bid_yuan * 100.0 > max_bid_fen:
        return None
    profit = net - bid_yuan * 100.0
    if profit <= 0:
        return None
    roi = profit / max(1.0, bid_yuan * 100.0)
    priority = (profit / 100.0) * (0.60 + 0.40 * min(3.0, roi))
    return {
        'creator': c, 'brief': brief, 'slot_day': slot_day,
        'ask': ask, 'bid_yuan': bid_yuan, 'net_fen': net,
        'profit_fen': profit, 'roi': roi, 'priority': priority,
        'views': views, 'rate': rate, 'orders': orders,
        'quality': _creator_quality(c, card),
    }


def _best_brief_candidate(obs, c, card, slot_day, confidence):
    best = None
    for b in VALID_BRIEFS:
        cand = _evaluate_candidate(obs, c, card, b, slot_day, confidence)
        if cand is not None and (best is None or cand['priority'] > best['priority']):
            best = cand
    return best


def _creator_quality(c, card):
    pav = max(1.0, _f(card.get('prior_avg_views'), DEFAULT_VIEWS))
    saves = max(0.0, _f(card.get('prior_saves_per_1000_views'), DEFAULT_ORDER_RATE))
    aud = max(1.0, _f(card.get('audience_estimate'), 3500.0))
    q = 1.0
    q *= (pav / DEFAULT_VIEWS) ** 0.16
    q *= (max(0.2, saves) / DEFAULT_ORDER_RATE) ** 0.12
    q *= (aud / 3500.0) ** 0.08
    co = _cobs(c)
    panel = co.get('panel_signal')
    if panel is not None:
        q *= (0.85 + 0.15 * panel)
    ratios = co.get('view_ratios') or []
    if ratios:
        r = sum(ratios[-3:]) / float(len(ratios[-3:]))
        q *= (0.90 + 0.10 * _clamp(r, 0.6, 1.5))
    return _clamp(q, 0.65, 1.45)


def _reset_state():
    global _STATE
    _STATE = _new_state()


def _overlap_penalty(obs, c, slot_day, selected):
    '''Penalty when another booked post may claim the same purchase within 9 days.'''
    if slot_day is None:
        return 0.0
    try:
        slot_day = int(slot_day)
    except Exception:
        return 0.0
    others = []
    for it in obs.get('ongoing') or []:
        if not isinstance(it, dict):
            continue
        oc = it.get('creator')
        if oc == c:
            continue
        try:
            others.append((oc, int(it.get('day'))))
        except Exception:
            pass
    for sc in selected:
        if sc.get('creator') != c:
            others.append((sc.get('creator'), int(sc.get('slot_day'))))
    pf = 1.0
    for oc, od in others:
        d = abs(slot_day - od)
        if d <= 9:
            ov = _STATE['overlap'].get((c, oc))
            if ov is not None:
                pf *= (1.0 - 0.35 * ov)
            elif CATEGORY_GROUP.get(c) == CATEGORY_GROUP.get(oc):
                pf *= 0.94
    return _clamp(pf, 0.50, 1.0)


def _adjust_candidate(cand, pf, confidence):
    if pf >= 0.999:
        return cand
    net = cand['net_fen'] * pf
    bid = _i(cand.get('bid_yuan'), 0)
    max_bid = net * (0.90 + 0.05 * confidence)
    if bid * 100.0 > max_bid:
        bid = int(max_bid // 100)
        if bid < _i(cand.get('ask'), 0):
            return None
    profit = net - bid * 100.0
    if profit <= 0:
        return None
    out = dict(cand)
    out['net_fen'] = net
    out['profit_fen'] = profit
    out['bid_yuan'] = bid
    out['roi'] = profit / max(1.0, bid * 100.0)
    out['priority'] = (profit / 100.0) * (0.60 + 0.40 * min(3.0, out['roi']))
    return out


def _option_reserve(obs, confidence):
    '''Reserve future strike cash only for options that still look valuable.'''
    day = _i(obs.get('day'), 0)
    remaining = _i(obs.get('remaining_fen'), 0)
    creators = obs.get('creators') if isinstance(obs.get('creators'), dict) else {}
    total = 0.0
    for c in VALID_CREATORS:
        card = creators.get(c)
        if not isinstance(card, dict):
            continue
        opt = card.get('option')
        if not isinstance(opt, dict):
            continue
        oday = _i(opt.get('day'), -1)
        expires = _i(opt.get('expires'), -1)
        strike = _i(opt.get('strike_yuan'), 0)
        if strike <= 0 or oday <= day or oday > 42 or day > expires:
            continue
        best_net = 0.0
        for b in VALID_BRIEFS:
            raw_net, views, rate, orders = _expected_net_fen(obs, c, card, b, slot_day=oday)
            net = raw_net * INCREMENTAL * _stock_factor(obs)
            if net > best_net:
                best_net = net
        if best_net > strike * 100.0 * (1.10 + 0.10 * (1.0 - confidence)):
            total += strike * 100.0
    return min(total, remaining)


def _option_plan(obs, c, card, first, confidence):
    day = _i(obs.get('day'), 0)
    od = card.get('option_day')
    fee = _i(card.get('option_fee_yuan'), 0)
    strike = _i(card.get('option_strike_yuan'), 0)
    if od is None or fee <= 0 or strike <= 0:
        return None
    if isinstance(card.get('option'), dict):
        return None
    try:
        od = int(od)
    except Exception:
        return None
    if od <= day or od > 42 or od <= _i(first.get('slot_day'), 0):
        return None
    if _slot_taken(obs, c, od):
        return None
    second = None
    for b in VALID_BRIEFS:
        raw_net, views, rate, orders = _expected_net_fen(obs, c, card, b, slot_day=od)
        net = raw_net * INCREMENTAL * _stock_factor(obs)
        gap = abs(od - _i(first.get('slot_day'), 0))
        if gap <= 7:
            net *= 0.66
        elif gap <= 14:
            net *= 0.83
        if second is None or net > second[0]:
            second = (net, b, views)
    if not second:
        return None
    sec_net, sec_brief, sec_views = second
    extra_cost = (fee + strike) * 100.0
    inc = sec_net - extra_cost
    if inc <= max(300000.0, extra_cost * 0.55):
        return None
    if sec_net < extra_cost * 1.25:
        return None
    total_cost = _i(first.get('bid_yuan'), 0) * 100.0 + fee * 100.0 + strike * 100.0
    return {
        'deal': 'option', 'bid_yuan': _i(first.get('bid_yuan'), 0),
        'fee_fen': fee * 100.0, 'strike_fen': strike * 100.0,
        'second_brief': sec_brief, 'second_slot': od, 'second_net': sec_net,
        'second_views': sec_views, 'incremental_profit': inc,
        'total_cost': total_cost,
    }


def _choose_survey(obs, confidence, budget_after, cands):
    day = _i(obs.get('day'), 0)
    if obs.get('research_busy'):
        return None
    if day > 9 or _STATE.get('surveys_done', 0) >= 1:
        return None
    if budget_after < SURVEY_FEE * 12:
        return None
    if confidence >= 0.75:
        return None
    top = []
    for cand in cands:
        c = cand.get('creator')
        if c in VALID_CREATORS and c not in top:
            top.append(c)
        if len(top) >= 2:
            break
    if len(top) < 2:
        return None
    pair = tuple(sorted(top[:2]))
    if _STATE['overlap'].get(pair) is not None:
        return None
    return list(pair)


def _evaluate_presale(obs, c, card, confidence):
    ps = card.get('presale')
    if not isinstance(ps, dict):
        return None
    day = _i(obs.get('day'), 0)
    pday = _i(ps.get('day'), 0)
    if pday <= day or pday > 42:
        return None
    if _slot_taken(obs, c, pday):
        return None
    units = max(0, _i(ps.get('units'), 0))
    guarantee = max(0, _i(ps.get('guarantee_yuan'), 0))
    comm = max(0, _i(ps.get('commission_yuan'), 0))
    if units <= 0 or guarantee <= 0:
        return None
    cap = max(0, _i(obs.get('presale_capacity'), 0))
    if cap <= 0:
        return None
    units = min(units, cap)
    best = None
    for b in VALID_BRIEFS:
        raw_net, views, rate, orders = _expected_net_fen(obs, c, card, b, slot_day=pday)
        exp_orders = orders * 0.90
        if best is None or exp_orders > best[0]:
            best = (exp_orders, b, views, rate)
    if not best:
        return None
    exp_orders, brief, views, rate = best
    exp_orders = min(exp_orders, float(units))
    if exp_orders <= 0.5:
        return None
    refund = _clamp(_STATE['refund_rate'] + 0.06, 0.05, 0.50)
    net = exp_orders * _net_per_presale_order(refund) - guarantee * 100.0
    lock = (guarantee + units * comm) * 100.0
    sell_through = exp_orders / float(units)
    if sell_through < 0.18:
        return None
    if net <= 0:
        return None
    min_profit = max(80000.0, guarantee * 100.0 * (0.20 + 0.15 * (1.0 - confidence)))
    if net < min_profit:
        return None
    roi = net / max(1.0, lock)
    return {
        'creator': c, 'brief': brief, 'day': pday, 'units': units,
        'guarantee_fen': guarantee * 100.0, 'commission_fen': comm * 100.0,
        'lock_fen': lock, 'net_fen': net, 'expected_orders': exp_orders,
        'sell_through': sell_through, 'roi': roi, 'priority': net,
    }


def _choose_presale(obs, confidence, budget_avail, selected):
    if confidence < 0.20:
        return None
    used = {s.get('creator') for s in selected}
    creators = obs.get('creators') if isinstance(obs.get('creators'), dict) else {}
    best = None
    for c in VALID_CREATORS:
        if c in used:
            continue
        card = creators.get(c)
        if not isinstance(card, dict):
            continue
        ev = _evaluate_presale(obs, c, card, confidence)
        if not ev:
            continue
        if ev['lock_fen'] > budget_avail * 0.50:
            continue
        if budget_avail - ev['lock_fen'] < 2000000.0:
            continue
        min_roi = 0.35 + 0.15 * (1.0 - confidence)
        if ev['roi'] < min_roi:
            continue
        if best is None or ev['priority'] > best['priority']:
            best = ev
    if not best:
        return None
    return {'creator': best['creator'], 'brief': best['brief']}


def _select_actions(obs, budget_fen, confidence):
    day = _i(obs.get('day'), 0)
    rounds = _i(obs.get('rounds'), 35)
    if day > rounds or day > 35:
        return {}
    creators = obs.get('creators') if isinstance(obs.get('creators'), dict) else {}
    selected = []
    spent = 0.0

    # 1. Exercise active option rights first; they are already paid for.
    for c in VALID_CREATORS:
        card = creators.get(c)
        if not isinstance(card, dict):
            continue
        opt = card.get('option')
        if not isinstance(opt, dict):
            continue
        open_day = _i(opt.get('open_day'), 0)
        expires = _i(opt.get('expires'), 0)
        oday = _i(opt.get('day'), 0)
        strike = _i(opt.get('strike_yuan'), 0)
        if day < open_day or day > expires or oday <= day or oday > 42 or strike <= 0:
            continue
        best = None
        for b in VALID_BRIEFS:
            raw_net, views, rate, orders = _expected_net_fen(obs, c, card, b, slot_day=oday)
            net = raw_net * INCREMENTAL * _stock_factor(obs)
            net *= _overlap_penalty(obs, c, oday, selected)
            if best is None or net > best[0]:
                best = (net, b, views)
        if not best:
            continue
        net, brief, views = best
        profit = net - strike * 100.0
        min_profit = max(40000.0, strike * 100.0 * (0.10 + 0.08 * (1.0 - confidence)))
        if day >= expires:
            min_profit = min(min_profit, max(10000.0, strike * 100.0 * 0.03))
        if profit < min_profit:
            continue
        cost = strike * 100.0
        if spent + cost > budget_fen:
            continue
        selected.append({
            'creator': c, 'brief': brief, 'slot_day': oday, 'bid_yuan': strike,
            'deal': 'renew', 'net_fen': net, 'profit_fen': profit,
            'priority': profit, 'roi': profit / max(1.0, cost), 'views': views,
        })
        spent += cost

    # Reserve cash for options we may exercise later.
    reserve = _option_reserve(obs, confidence)
    for s in selected:
        if s.get('deal') == 'renew':
            reserve -= _i(s.get('bid_yuan'), 0) * 100.0
    reserve = max(0.0, reserve)
    available = max(0.0, budget_fen - spent - reserve)

    remaining_days = max(1, 35 - day + 1)
    factor = _clamp(1.8 / remaining_days, 0.055, 1.0)
    if day >= 34:
        factor = 1.0
    daily_cap = available * factor

    # 2. Build new normal proposals.
    used = {s.get('creator') for s in selected}
    cands = []
    for c in VALID_CREATORS:
        if c in used:
            continue
        card = creators.get(c)
        if not isinstance(card, dict):
            continue
        slot = card.get('slot_day')
        if slot is None:
            continue
        cand = _best_brief_candidate(obs, c, card, slot, confidence)
        if not cand:
            continue
        pf = _overlap_penalty(obs, c, slot, selected)
        cand = _adjust_candidate(cand, pf, confidence)
        if not cand:
            continue
        cand['deal'] = 'single'
        cands.append(cand)
    cands.sort(key=lambda x: x['priority'], reverse=True)

    max_new = 2 if day <= 20 else (3 if day <= 30 else 4)
    new_count = 0
    total_cap = min(available, daily_cap)
    for cand in cands:
        if new_count >= max_new:
            break
        cost = cand['bid_yuan'] * 100.0
        if spent + cost > budget_fen:
            continue
        if spent + cost > total_cap and cand['roi'] < 0.75:
            continue
        if cost > available * 0.60 and cand['roi'] < 0.90:
            continue
        selected.append(cand)
        spent += cost
        new_count += 1

    # Early exploration: if strict thresholds found nothing, permit one
    # near-breakeven high-reach post to obtain calibration data.
    if new_count == 0 and day <= 5 and available > 0:
        relaxed = []
        for c in VALID_CREATORS:
            if c in used:
                continue
            card = creators.get(c)
            if not isinstance(card, dict):
                continue
            slot = card.get('slot_day')
            if slot is None:
                continue
            ask = _i(card.get('ask_yuan'), 0)
            if ask <= 0:
                continue
            best = None
            for b in VALID_BRIEFS:
                raw_net, views, rate, orders = _expected_net_fen(obs, c, card, b, slot_day=slot)
                net = raw_net * INCREMENTAL * _stock_factor(obs)
                if best is None or net > best[0]:
                    best = (net, b, views)
            if not best:
                continue
            net, brief, views = best
            if net > ask * 100.0 * 0.95:
                relaxed.append({
                    'creator': c, 'brief': brief, 'slot_day': int(slot),
                    'bid_yuan': ask, 'deal': 'single', 'net_fen': net,
                    'profit_fen': net - ask * 100.0,
                    'priority': net - ask * 100.0,
                    'roi': (net - ask * 100.0) / max(1.0, ask * 100.0),
                    'views': views,
                })
        if relaxed:
            relaxed.sort(key=lambda x: x['priority'], reverse=True)
            cand = relaxed[0]
            cost = cand['bid_yuan'] * 100.0
            if spent + cost <= budget_fen and cost <= available * 0.50:
                selected.append(cand)
                spent += cost
                new_count += 1

    # 3. Upgrade selected singles to option deals when the second slot has
    # enough incremental value to justify fee + strike.
    for s in selected:
        if s.get('deal') != 'single':
            continue
        c = s['creator']
        card = creators.get(c)
        if not isinstance(card, dict):
            continue
        plan = _option_plan(obs, c, card, s, confidence)
        if not plan:
            continue
        fee = plan['fee_fen']
        if spent + fee > budget_fen:
            continue
        if budget_fen - (spent + fee) < plan['strike_fen'] * 1.10:
            continue
        if plan['incremental_profit'] < max(200000.0, plan['total_cost'] * 0.25):
            continue
        s['deal'] = 'option'
        s['option_plan'] = plan
        spent += fee

    # 4. Survey and presale decisions.
    survey = _choose_survey(obs, confidence, budget_fen - spent - reserve, cands)
    survey_fee = SURVEY_FEE if survey else 0.0
    presale_budget = max(0.0, budget_fen - spent - reserve - survey_fee)
    presale = _choose_presale(obs, confidence, presale_budget, selected)

    action = {}
    book = []
    for s in selected:
        book.append({
            'creator': s['creator'], 'brief': s['brief'],
            'deal': s.get('deal', 'single'), 'bid_yuan': int(s['bid_yuan']),
        })
    if book:
        action['book'] = book
    if survey:
        action['survey'] = survey
    if presale:
        action['presale'] = presale

    # Record expected views for later calibration against actual receipts.
    for s in selected:
        c = s['creator']
        b = s['brief']
        slot = _i(s.get('slot_day'), 0)
        card = creators.get(c) or {}
        if slot > 0:
            _STATE.setdefault('expected_posts', {})[(c, b, slot)] = _expected_views(obs, c, card, b)
    return action


def _sanitize_action(obs, action):
    '''Final hard validation against budget, enums and duplicate creators.'''
    if not isinstance(action, dict):
        return {}
    day = _i(obs.get('day'), 0)
    remaining = max(0, _i(obs.get('remaining_fen'), 0))
    creators = obs.get('creators') if isinstance(obs.get('creators'), dict) else {}
    out = {}

    survey = action.get('survey')
    survey_fee = 0.0
    if isinstance(survey, list) and len(survey) == 2 and survey[0] != survey[1] and all(x in VALID_CREATORS for x in survey):
        survey_fee = SURVEY_FEE
    else:
        survey = None

    presale = action.get('presale')
    ps_lock = 0.0
    if isinstance(presale, dict):
        c = presale.get('creator')
        b = presale.get('brief')
        card = creators.get(c) if c in VALID_CREATORS else None
        ps = card.get('presale') if isinstance(card, dict) else None
        if c in VALID_CREATORS and b in VALID_BRIEFS and isinstance(ps, dict):
            units = max(0, _i(ps.get('units'), 0))
            guarantee = max(0, _i(ps.get('guarantee_yuan'), 0))
            comm = max(0, _i(ps.get('commission_yuan'), 0))
            ps_lock = (guarantee + units * comm) * 100.0
            presale = {'creator': c, 'brief': b}
        else:
            presale = None
    else:
        presale = None

    if survey_fee + ps_lock > remaining:
        presale = None
        ps_lock = 0.0
    if survey_fee + ps_lock > remaining:
        survey = None
        survey_fee = 0.0

    available_for_book = max(0.0, remaining - survey_fee - ps_lock)
    book = []
    seen = set()
    total_book = 0.0
    raw_book = action.get('book') if isinstance(action.get('book'), list) else []
    for p in raw_book:
        if not isinstance(p, dict):
            continue
        c = p.get('creator')
        b = p.get('brief')
        d = p.get('deal')
        bid = _i(p.get('bid_yuan'), -1)
        if c not in VALID_CREATORS or b not in VALID_BRIEFS or d not in ('single', 'option', 'renew'):
            continue
        if c in seen or bid < 0 or bid > 420000:
            continue
        card = creators.get(c) if isinstance(creators.get(c), dict) else {}
        cost = bid * 100.0
        if d == 'renew':
            opt = card.get('option')
            if not isinstance(opt, dict):
                continue
            strike = _i(opt.get('strike_yuan'), 0)
            if bid < strike:
                continue
            if day < _i(opt.get('open_day'), 0) or day > _i(opt.get('expires'), 0):
                continue
        elif d == 'option':
            ask = _i(card.get('ask_yuan'), 0)
            if bid < ask:
                continue
            cost += _i(card.get('option_fee_yuan'), 0) * 100.0
        else:
            ask = _i(card.get('ask_yuan'), 0)
            if bid < ask:
                continue
        if total_book + cost > available_for_book:
            continue
        total_book += cost
        seen.add(c)
        book.append({'creator': c, 'brief': b, 'deal': d, 'bid_yuan': int(bid)})

    if presale is not None and presale.get('creator') in seen:
        presale = None
    if book:
        out['book'] = book
    if survey:
        out['survey'] = survey
    if presale:
        out['presale'] = presale
    return out


def decide(observation):
    '''Main entry point called once per business day. Always returns JSON-safe dict.'''
    global _STATE
    try:
        if not isinstance(observation, dict):
            observation = {}
        day = _i(observation.get('day'), 0)
        if day <= 1 and _STATE.get('initialized') and _STATE.get('last_day', 0) > 1:
            _reset_state()
        _update_state(observation)
        _extra_calibration(observation)
        _STATE.setdefault('expected_posts', {})
        _STATE.setdefault('view_calibrated', set())
        if day > 35:
            return {}
        remaining = _i(observation.get('remaining_fen'), 0)
        if remaining <= 0:
            return {}
        confidence = _confidence(observation)
        action = _select_actions(observation, remaining, confidence)
        action = _sanitize_action(observation, action)
        json.dumps(action, ensure_ascii=False)
        _STATE['last_action'] = action
        return action
    except Exception:
        return {}
