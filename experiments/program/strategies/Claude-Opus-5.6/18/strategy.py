"""County service-partner cooperation strategy (standard library only).

decide(observation) returns one valid Action object for the current week.

The process is used for one independent market at a time and may retain
module-level memory across the 12 weekly calls.
"""

from __future__ import annotations

import math

# ---------------------------------------------------------------------------
# Contract constants (fen)
# ---------------------------------------------------------------------------
WEEKS = 12
COUNTY_MERCHANTS = 300
ORDER_MARGIN = 640                 # 740 service fee - 100 fulfilment fee
FIXED_WEEKLY = 600_000             # 6,000 yuan / week
COACH_DAY = 80_000                 # 800 yuan / person-day
COACH_CAP = 14                     # merchants per person-day
TOTAL_COACH_DAYS = 20

# Pricing: fraction of estimated gross value we are willing to give away as
# expected compensation to a provider.  The remainder is expected surplus.
MAX_EXPECTED_COST_RATIO = 0.90

# Award mix.  A majority is guaranteed listing award so that even a fairly
# risk-averse provider sees an attractive offer; the conditional awards give
# upside and reduce our expected cost when a merchant does not redeem.
BASE_W_LIST = 0.65
BASE_W_FIRST = 0.18
BASE_W_RETAIN = 0.17

# Coaching assumptions.  A coach-day is expensive (80,000 fen), so we only
# use it when the observable pending-merchant order flow is high enough.
COACH_HORIZON = 4.0                # expected weeks a coaching intervention helps
COACH_PAUSE_RISK = 0.5             # share of pending merchants that would pause
COACH_NEW_LIFT = 0.80              # incremental share for new merchants
COACH_EXIST_LIFT = 0.35            # incremental share for existing merchants
COACH_CUM_DAYS_CAP = 120           # project-level prudence cap

# ---------------------------------------------------------------------------
# Per-process memory
# ---------------------------------------------------------------------------
_STATE = None


def _reset_state():
    global _STATE
    _STATE = {
        'round': 0,
        'processed_receipt_week': 0,
        'cum_listed': {},
        'cum_existing': {},
        'cum_first': {},
        'cum_first_orders': {},
        'cum_due': {},
        'cum_retained': {},
        'cum_managed_orders': {},
        'cum_managed_active': {},
        'cum_paused': {},
        'cum_restored': {},
        'cum_helped': {},
        'county_sector_listed': {},
        'shortfall': {},
        'last_offers': {},
        'last_board': {},
        'last_receipt_cells': {},
        'cum_coach_days': 0,
    }


def _state():
    global _STATE
    if _STATE is None:
        _reset_state()
    return _STATE


# ---------------------------------------------------------------------------
# Basic helpers
# ---------------------------------------------------------------------------
def _i(value, default=0):
    try:
        return int(value)
    except Exception:
        return default


def _f(value, default=0.0):
    try:
        return float(value)
    except Exception:
        return default


def _clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _sector(row):
    s = row.get('sector', 'dining')
    return s if s in ('dining', 'leisure') else 'dining'


def _key(row):
    return (_i(row.get('partner_id'), -1), _sector(row))


def _county(partner_id):
    return (partner_id + 1) // 2


def _board_map(obs):
    out = {}
    for row in obs.get('board') or []:
        k = _key(row)
        if k[0] >= 1 and k[0] <= 8 and k not in out:
            out[k] = row
    return out


def _receipt_cells(obs):
    rec = obs.get('last_receipt') or {}
    out = {}
    for row in rec.get('cells') or []:
        k = _key(row)
        if k[0] >= 1 and k[0] <= 8 and k not in out:
            out[k] = row
    return out


def _g(d, key, default=0):
    return d.get(key, default)


# ---------------------------------------------------------------------------
# Receipt ingestion
# ---------------------------------------------------------------------------
def _ingest_receipt(obs, st):
    rec = obs.get('last_receipt')
    if not rec:
        return
    week = _i(rec.get('week'), 0)
    if week <= 0 or week <= st['processed_receipt_week']:
        return
    st['processed_receipt_week'] = week
    cells = _receipt_cells(obs)
    st['last_receipt_cells'] = cells

    for key, c in cells.items():
        partner, _ = key
        county = _county(partner)
        listed = max(0, _i(c.get('listed')))
        existing = max(0, _i(c.get('existing')))
        first = max(0, _i(c.get('first')))
        first_orders = max(0, _i(c.get('first_orders')))
        due = max(0, _i(c.get('due')))
        retained = max(0, _i(c.get('retained')))
        managed_orders = max(0, _i(c.get('managed_orders')))
        managed_active = max(0, _i(c.get('managed_active')))
        paused = max(0, _i(c.get('paused')))
        restored = max(0, _i(c.get('restored')))
        helped = max(0, _i(c.get('helped')))

        prev_total = _g(st['cum_listed'], key, 0)
        st['cum_listed'][key] = prev_total + listed
        st['cum_existing'][key] = _g(st['cum_existing'], key, 0) + existing
        st['cum_first'][key] = _g(st['cum_first'], key, 0) + first
        st['cum_first_orders'][key] = _g(st['cum_first_orders'], key, 0) + first_orders
        st['cum_due'][key] = _g(st['cum_due'], key, 0) + due
        st['cum_retained'][key] = _g(st['cum_retained'], key, 0) + retained
        st['cum_managed_orders'][key] = _g(st['cum_managed_orders'], key, 0) + managed_orders
        st['cum_managed_active'][key] = _g(st['cum_managed_active'], key, 0) + managed_active
        st['cum_paused'][key] = _g(st['cum_paused'], key, 0) + paused
        st['cum_restored'][key] = _g(st['cum_restored'], key, 0) + restored
        st['cum_helped'][key] = _g(st['cum_helped'], key, 0) + helped

        # There are 300 merchants per county AND sector (8 pools in total).
        # Both partner firms in the same county-sector share that pool.
        ckey = (county, _sector(c))
        old_pool = _g(st['county_sector_listed'], ckey, 0)
        new_pool = min(COUNTY_MERCHANTS, old_pool + listed)
        st['county_sector_listed'][ckey] = new_pool

        # Acceptance diagnostic for this provider-cell.
        prev = st['last_offers'].get(key)
        if prev:
            prev_places = max(0, _i(prev.get('places')))
            prev_cap = max(0, _i(prev.get('cap')))
            expected = min(prev_places, prev_cap)
            if expected > 0 and listed < expected:
                if old_pool + listed < COUNTY_MERCHANTS:
                    st['shortfall'][key] = _g(st['shortfall'], key, 0) + 1
                else:
                    st['shortfall'][key] = 0
            elif expected > 0 and listed >= expected:
                old = _g(st['shortfall'], key, 0)
                st['shortfall'][key] = max(0, old - 1)


# ---------------------------------------------------------------------------
# Estimates
# ---------------------------------------------------------------------------
def _prior_p3(row):
    hist = max(0, _i(row.get('historical_cases')))
    ret = max(0, _i(row.get('historical_retained')))
    if ret > hist:
        ret = hist
    return _clamp((ret + 1.0) / (hist + 2.0), 0.05, 0.95)


def _prior_p1(p3):
    return _clamp(0.40 + 0.60 * p3, 0.35, 0.95)


def _cell_estimates(key, row, st):
    """Return p1, p3, existing share, active-week order rate, EV per case."""
    cum_l = _g(st['cum_listed'], key, 0)
    cum_e = _g(st['cum_existing'], key, 0)
    cum_f = _g(st['cum_first'], key, 0)
    cum_d = _g(st['cum_due'], key, 0)
    cum_r = _g(st['cum_retained'], key, 0)
    cum_mo = _g(st['cum_managed_orders'], key, 0)
    cum_ma = _g(st['cum_managed_active'], key, 0)

    p3_prior = _prior_p3(row)          # unconditional 3-week retention
    p1_prior = _prior_p1(p3_prior)     # first-week redemption probability
    q2_prior = _clamp(p3_prior / max(0.05, p1_prior), 0.02, 0.98)

    # Bayesian-style shrinkage toward the historical prior.
    prior_n = 4.0
    if cum_l > 0:
        p1_obs = (cum_f + 1.0) / (cum_l + 2.0)
        p1 = (prior_n * p1_prior + cum_l * p1_obs) / (prior_n + cum_l)
    else:
        p1 = p1_prior
    # cum_due already conditions on first-week redemption, so retained/due
    # estimates q^2 (the chance of continuing the next two weeks), not the
    # unconditional three-week probability.
    if cum_d > 0:
        q2_obs = (cum_r + 1.0) / (cum_d + 2.0)
        q2 = (prior_n * q2_prior + cum_d * q2_obs) / (prior_n + cum_d)
    else:
        q2 = q2_prior
    p1 = _clamp(p1, 0.05, 0.98)
    q2 = _clamp(q2, 0.01, 0.98)
    p3 = _clamp(p1 * q2, 0.01, 0.98)

    if cum_l > 0:
        existing_share = (2.0 + cum_e) / (4.0 + cum_l)
    else:
        existing_share = 0.50
    existing_share = _clamp(existing_share, 0.0, 1.0)

    # Weekly orders per active merchant: board gives current market demand,
    # receipts give realized program performance.  Blend conservatively.
    recent_orders = max(0, _i(row.get('recent_orders')))
    recent_active = max(0, _i(row.get('recent_active')))
    search = max(1, _i(row.get('search_index'), 100))
    # Shrink the raw ratio toward a 2-order prior to avoid explosive
    # estimates when recent_active is tiny or zero.
    d_board = (recent_orders + 4.0) / (recent_active + 2.0)
    if recent_orders <= 0 and recent_active <= 0:
        d_board = max(0.5, search / 100.0)
    d_board = _clamp(d_board, 0.0, 30.0)

    if cum_ma > 0:
        d_obs = cum_mo / cum_ma
        d = (20.0 * d_board + cum_ma * d_obs) / (20.0 + cum_ma)
    else:
        d = d_board
    d = _clamp(d, 0.0, 100.0)

    # Expected number of active weeks after listing.  If p3 is the chance of
    # three consecutive redeemed weeks, p1 * p_cont^2 = p3, so the weekly
    # continuation probability is sqrt(p3 / p1).
    remaining = max(1, 14 - _i(st.get('_week'), 1) + 1)
    p_cont = math.sqrt(q2)
    if p_cont >= 0.999:
        active_weeks = p1 * remaining
    else:
        active_weeks = p1 * (1.0 - p_cont ** remaining) / (1.0 - p_cont)
    active_weeks = _clamp(active_weeks, 0.0, float(remaining))

    # Only part of a listed merchant's orders is incremental.  New merchants
    # contribute essentially all their orders; existing merchants already have
    # a baseline, so use a conservative lift factor.
    inc_factor = (1.0 - existing_share) * COACH_NEW_LIFT + existing_share * COACH_EXIST_LIFT
    inc_factor = _clamp(inc_factor, 0.15, 1.0)

    # Search index is a relative demand signal within this observation.
    # It is normalized by the median county-sector search index later.
    median_si = _g(st, '_median_search', 100)
    si_mult = _clamp(0.75 + 0.25 * (search / max(1.0, median_si)), 0.60, 1.40)
    quality_mult = 0.85 + 0.30 * p3

    ev_fen = (d * active_weeks * inc_factor * si_mult * quality_mult * ORDER_MARGIN)
    return {
        'p1': p1,
        'p3': p3,
        'existing_share': existing_share,
        'd_active': d,
        'active_weeks': active_weeks,
        'ev_fen': max(0.0, ev_fen),
    }


# ---------------------------------------------------------------------------
# Pricing
# ---------------------------------------------------------------------------
def _offer_terms(key, row, est, st, county_util):
    """Return (places_cap, listing, first, retain, T, exp_cost, ev)."""
    cap = max(0, _i(row.get('declared_capacity')))
    if cap <= 0:
        return None

    rival = max(0, _i(row.get('rival_offer_fen')))
    p1 = est['p1']
    p3 = est['p3']
    ev = est['ev_fen']

    # A provider needs a reason to serve us rather than the rival platform.
    # Small premium over the public rival quote, larger when the county looks
    # capacity-constrained by rival listings.
    if rival > 0:
        premium = max(10, int(round(rival * 0.05)))
        if county_util >= 0.80:
            premium = max(premium, int(round(rival * 0.10)), 20)
        elif county_util <= 0.20:
            premium = min(premium, max(1, int(round(rival * 0.03))))
    else:
        premium = 1

    # Match (or slightly beat) the rival quote whenever the case still has
    # positive expected surplus.  A cap below the rival quote merely loses
    # profitable capacity; a cap above expected value loses money.
    target_expected = float(rival + premium)
    # If there is no rival quote, a token 1-fen offer is unlikely to be taken
    # seriously; use a modest floor that still leaves ample expected surplus.
    if rival == 0 and ev > 0.0:
        target_expected = max(target_expected, min(200.0, ev * 0.50))
    max_expected_cost = ev * MAX_EXPECTED_COST_RATIO
    if target_expected > max_expected_cost:
        # Accept a thin positive margin when the rival is merely close to our
        # estimate, but never bid above 98% of expected gross value.
        if target_expected > ev * 0.98:
            return None
    if target_expected <= 0.0:
        return None

    short = _g(st['shortfall'], key, 0)
    w_list = BASE_W_LIST
    if short >= 1:
        w_list = 0.75
    if short >= 2:
        w_list = 0.85
    w_list = _clamp(w_list, 0.50, 0.90)
    w_first = (1.0 - w_list) * 0.5
    w_retain = 1.0 - w_list - w_first

    denom = w_list + w_first * p1 + w_retain * p3
    denom = _clamp(denom, 0.15, 1.0)
    total = int(math.ceil(target_expected / denom))
    if total < 1:
        total = 1

    listing = int(round(total * w_list))
    first = int(round(total * w_first))
    retain = total - listing - first
    if retain < 0:
        retain = 0
        first = total - listing
    if first < 0:
        first = 0
        listing = total

    expected_cost = listing + p1 * first + p3 * retain
    return {
        'cap': cap,
        'listing': listing,
        'first': first,
        'retain': retain,
        'total': total,
        'expected_cost': expected_cost,
        'ev': ev,
        'surplus': ev - expected_cost,
    }


# ---------------------------------------------------------------------------
# Coach planning
# ---------------------------------------------------------------------------
def _plan_coaches(obs, st, board):
    """Return dict key -> coach_days (only positive entries)."""
    if _i(obs.get('round'), 1) < 2:
        return {}
    cells = st.get('last_receipt_cells') or {}
    if not cells:
        return {}
    max_days = max(0, _i(obs.get('coach_days'), TOTAL_COACH_DAYS))
    cumulative_left = max(0, COACH_CUM_DAYS_CAP - _g(st, 'cum_coach_days', 0))
    max_days = min(max_days, cumulative_left)
    if max_days <= 0:
        return {}

    week = _i(obs.get('round'), 1)
    remaining = max(1, 14 - week + 1)
    horizon = min(COACH_HORIZON, float(remaining))

    # Each candidate is one marginal coach-day, because a day covers at most
    # 14 merchants and later days in the same cell may have fewer candidates.
    day_candidates = []
    for key, c in cells.items():
        pending = max(0, _i(c.get('pending')))
        if pending <= 0:
            continue
        pending_active = max(0, _i(c.get('pending_active')))
        pending_paused = max(0, _i(c.get('pending_paused')))
        pending_orders = max(0, _i(c.get('pending_orders')))
        pending_existing = max(0, _i(c.get('pending_existing')))

        usable = min(pending, max(pending_active, pending_paused))
        if usable <= 0:
            continue

        denom_pending = pending_active if pending_active > 0 else pending
        avg_orders = pending_orders / max(1.0, float(denom_pending))
        e_pending = _clamp(pending_existing / max(1.0, float(pending)), 0.0, 1.0)
        inc_pending = ((1.0 - e_pending) * COACH_NEW_LIFT
                       + e_pending * COACH_EXIST_LIFT)
        # Expected incremental value of keeping one pending merchant active
        # for the coaching horizon, with a conservative pause-risk factor.
        value_per_merchant = (avg_orders * horizon * inc_pending
                              * COACH_PAUSE_RISK * ORDER_MARGIN)
        if value_per_merchant <= 0.0:
            continue

        max_cell_days = min(5, int(math.ceil(usable / float(COACH_CAP))))
        covered_prev = 0
        for d in range(1, max_cell_days + 1):
            covered = min(usable, d * COACH_CAP)
            marginal_covered = covered - covered_prev
            covered_prev = covered
            if marginal_covered <= 0:
                break
            net = marginal_covered * value_per_merchant - COACH_DAY
            if net > COACH_DAY * 0.20:
                day_candidates.append((net, key, d, marginal_covered))

    day_candidates.sort(reverse=True, key=lambda x: (x[0], x[1][0], x[1][1], x[2]))
    plan = {}
    used = 0
    for net, key, d, _covered in day_candidates:
        if used >= max_days:
            break
        # Only one unit for this key/day index; if an earlier day for the same
        # key was skipped, still allow later only when its marginal net is
        # positive (already checked).
        plan[key] = _g(plan, key, 0) + 1
        used += 1
    return plan


# ---------------------------------------------------------------------------
# Main decision
# ---------------------------------------------------------------------------
def decide(observation):
    obs = observation or {}
    st = _state()
    week = _i(obs.get('round'), 1)
    if week < 1:
        week = 1
    if week > WEEKS:
        week = WEEKS

    # A new market starts at round 1.  Reset memory so a process reused for a
    # fresh market does not inherit another market's history.
    if week == 1 and st['round'] != 0:
        _reset_state()
        st = _state()
    st['round'] = week
    st['_week'] = week

    _ingest_receipt(obs, st)

    available = max(0, _i(obs.get('available_fen')))
    board = _board_map(obs)
    st['last_board'] = board

    # Search-index normalization across the eight county-sector markets.
    # The same search index is repeated under both providers of a county-sector.
    si_by_cs = {}
    for row in board.values():
        c = _county(_i(row.get('partner_id')))
        sct = _sector(row)
        si_by_cs[(c, sct)] = max(1, _i(row.get('search_index'), 100))
    vals = sorted(si_by_cs.values()) or [100]
    median_si = vals[len(vals) // 2]
    st['_median_search'] = max(1, median_si)

    # County-level rival pressure.  rival_listed is repeated under both
    # providers, so use the combined declared capacity for the county-sector.
    county_cap = {1: 0, 2: 0, 3: 0, 4: 0}
    county_rival = {1: 0, 2: 0, 3: 0, 4: 0}
    for key, row in board.items():
        c = _county(key[0])
        county_cap[c] += max(0, _i(row.get('declared_capacity')))
        county_rival[c] = max(county_rival[c], max(0, _i(row.get('rival_listed'))))
    county_util = {}
    for c in (1, 2, 3, 4):
        county_util[c] = (county_rival[c] / float(max(1, county_cap[c])))

    # Estimate each cell and build candidate offers.
    candidates = {}
    for key, row in board.items():
        est = _cell_estimates(key, row, st)
        c = _county(key[0])
        terms = _offer_terms(key, row, est, st, county_util[c])
        if terms is None:
            continue
        rem_pool = max(0, COUNTY_MERCHANTS - _g(st['county_sector_listed'], (c, key[1]), 0))
        if rem_pool <= 0:
            continue
        terms['rem_pool'] = rem_pool
        terms['est'] = est
        candidates[key] = terms

    # Allocate each county-sector's shared 300-merchant pool.  Rank providers
    # by surplus per merchant; if one has a history of under-acceptance, its
    # priority is reduced.
    allocated = []  # list of (key, places, terms)
    pools = [(c, sct) for c in (1, 2, 3, 4) for sct in ('dining', 'leisure')]
    for c, sct in pools:
        c_candidates = [(k, v) for k, v in candidates.items()
                        if _county(k[0]) == c and k[1] == sct]
        if not c_candidates:
            continue

        def rank(item):
            k, v = item
            short = _g(st['shortfall'], k, 0)
            accept_factor = 1.0 / (1.0 + 0.5 * short)
            return (v['surplus'] * accept_factor, v['ev'], -v['total'])

        c_candidates.sort(key=rank, reverse=True)
        remaining = max(0, COUNTY_MERCHANTS - _g(st['county_sector_listed'], (c, sct), 0))
        for key, terms in c_candidates:
            if remaining <= 0:
                break
            places = min(terms['cap'], remaining)
            if places <= 0:
                continue
            allocated.append((key, places, terms))
            remaining -= places

    # Build coach plan.
    coach_plan = _plan_coaches(obs, st, board)

    # ------------------------------------------------------------------
    # Budget check.  Keep a reserve for the remaining fixed weekly fees plus
    # a small cushion for fulfilment costs.  The server only requires the new
    # commitment to be <= available_fen, but holding this reserve is prudent.
    # ------------------------------------------------------------------
    remaining_weeks = max(1, WEEKS - week + 1)
    fixed_reserve = remaining_weeks * FIXED_WEEKLY
    cushion = 1_000_000
    budget = max(0, available - fixed_reserve - cushion)

    # Create unit items so a binding budget is allocated by expected net value
    # per fen of committed capital.  Usually the capital is ample and all
    # positive-surplus units survive.
    items = []  # (ratio, kind, key, terms_or_days, net)
    for key, places, terms in allocated:
        exp_cost = max(1.0, terms['expected_cost'])
        net = terms['surplus']
        ratio = net / max(1.0, float(terms['total']))
        for idx in range(places):
            items.append((ratio, 'offer', key, terms, net))
    for key, days in coach_plan.items():
        # Recompute approximate net per coach day.  The planner only emitted
        # positive-net days; use a conservative ratio ordering.
        # Net value is not stored in plan, so rank coaches below equivalent
        # high-surplus offers but above clearly marginal ones.
        for _ in range(days):
            items.append((0.05, 'coach', key, None, COACH_DAY))

    items.sort(key=lambda x: (x[0], x[1]), reverse=True)
    chosen_offer_places = {}
    chosen_coach = {}
    spent = 0
    for ratio, kind, key, terms, net in items:
        if kind == 'offer':
            cost = terms['total']
            if spent + cost <= budget:
                chosen_offer_places[key] = chosen_offer_places.get(key, 0) + 1
                spent += cost
        else:
            cost = COACH_DAY
            if spent + cost <= budget and _g(chosen_coach, key, 0) < _g(coach_plan, key, 0):
                chosen_coach[key] = chosen_coach.get(key, 0) + 1
                spent += cost

    # If budget was ample, chosen_offer_places should equal all allocated
    # places.  If budget trimmed, pool allocation may have left some pool
    # unused; that is acceptable and safe.

    # ------------------------------------------------------------------
    # Build the final action.  Rows are unique by (partner_id, sector).
    # ------------------------------------------------------------------
    final = {}
    for key, places, terms in allocated:
        p = chosen_offer_places.get(key, 0)
        if p <= 0:
            continue
        row = {'partner_id': key[0], 'sector': key[1], 'places': int(p)}
        if terms['listing'] > 0:
            row['listing_fen'] = int(terms['listing'])
        if terms['first'] > 0:
            row['first_fen'] = int(terms['first'])
        if terms['retain'] > 0:
            row['retain_fen'] = int(terms['retain'])
        final[key] = row

    for key, days in chosen_coach.items():
        if days <= 0:
            continue
        row = final.get(key)
        if row is None:
            row = {'partner_id': key[0], 'sector': key[1]}
            final[key] = row
        row['coach_days'] = int(days)

    # Remember this week's offers for next week's acceptance diagnostics.
    last_offers = {}
    for key, row in final.items():
        board_row = board.get(key, {})
        last_offers[key] = {
            'places': _i(row.get('places')),
            'cap': max(0, _i(board_row.get('declared_capacity'))),
            'total': (_i(row.get('listing_fen')) + _i(row.get('first_fen'))
                      + _i(row.get('retain_fen'))),
            'coach_days': _i(row.get('coach_days')),
        }
    st['last_offers'] = last_offers
    st['cum_coach_days'] = _g(st, 'cum_coach_days', 0) + sum(chosen_coach.values())

    return {'offers': list(final.values())}
