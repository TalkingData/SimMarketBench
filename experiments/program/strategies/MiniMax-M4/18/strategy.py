# -*- coding: utf-8 -*-
"""Online policy for the county service-provider project.

The policy deliberately uses only the standard library.  It keeps a small
amount of in-process memory: offers made in earlier rounds, the cells' observed
conversion/retention, and an estimate of the order lift caused by managed
merchants.  The estimates are shrunk towards simple priors because the first
weeks contain very little information.
"""

import math

_STATE = None

# The weights are shares of the *expected* value of an offer.  They are
# converted to nominal listing/first/retain amounts using the current
# probabilities, so a low retention probability does not make the nominal
# retain quote explode without bound.
_TEMPLATES = {
    0: (0.00, 0.00, 1.00),   # pure retention
    1: (0.00, 0.15, 0.85),   # activation plus retention
    2: (0.05, 0.05, 0.90),   # small guaranteed component
    3: (0.00, 0.30, 0.70),   # stronger first-week activation
}
_TARGET_SCALE = 0.80
_RETAIN_CAP = 3.0
_TEMPLATE_NAMES = ("balanced", "listing", "first", "retain")


def _clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _num(x, default=0):
    try:
        if isinstance(x, bool):
            return default
        return int(x)
    except (TypeError, ValueError, OverflowError):
        return default


def _key(partner, sector):
    return "%s:%s" % (partner, sector)


def _cs_key(county, sector):
    return "%s:%s" % (county, sector)


def _new_state():
    return {
        "last_round": 0,
        "processed": set(),
        "stats": {},
        "cs": {},
        "offers": {},          # round -> key -> offer record
        "cohorts": {},         # receipt week -> key -> actual cohort
        "template": {},
        "last_board": {},
        "last_search": {},
        "last_action": None,
    }


def _stat(state, key):
    s = state["stats"].get(key)
    if s is None:
        s = {
            "n": 0,
            "existing": 0,
            "first": 0,
            "first_orders": 0,
            "due": 0,
            "retained": 0,
            "p_first_num": 1.0,
            "p_first_den": 2.0,
            # Full three-week retention probability (retained / listed).
            "p_ret_num": 1.0,
            "p_ret_den": 2.0,
            # Conditional continuation probability (retained / due).
            "cont_num": 1.0,
            "cont_den": 2.0,
            "prior_loaded": False,
            "fill": None,
            "mult": 1.0,
            "lift": None,
            "existing_rate": 0.0,
            "first_rate": 0.0,
            "first_orders_rate": 0.0,
            "ret_rate": 0.0,
            "managed_active": 0,
            "managed_orders": 0,
            "pending": 0,
            "pending_active": 0,
            "pending_orders": 0,
            "pending_paused": 0,
            "helped": 0,
            "restored": 0,
            "paused": 0,
            "coach_eff": 0.30,
            "coach_days": 0,
            "inc_frac": 0.50,
        }
        state["stats"][key] = s
    return s


def _template_stat(state, idx):
    t = state["template"].get(idx)
    if t is None:
        t = {
            "places": 0,
            "listed": 0,
            "first": 0,
            "first_orders": 0,
            "due": 0,
            "retained": 0,
            "eligible": 0,
            "cost": 0,
        }
        state["template"][idx] = t
    return t


def _board_maps(observation):
    rows = {}
    cs = {}
    for row in observation.get("board", []) or []:
        try:
            pid = int(row.get("partner_id"))
            sector = str(row.get("sector"))
        except (TypeError, ValueError):
            continue
        rows[_key(pid, sector)] = row
        county = _num(row.get("county_id"), (pid + 1) // 2)
        cs[_cs_key(county, sector)] = row
    return rows, cs


def _update_template(state, idx, places, cell, old_cell=None, old_listed=0):
    if idx is None:
        return
    t = _template_stat(state, idx)
    t["places"] += _num(places)
    t["listed"] += _num(cell.get("listed"))
    t["first"] += _num(cell.get("first"))
    t["first_orders"] += _num(cell.get("first_orders"))
    # Listing and first-week costs belong to the current cohort.
    t["cost"] += _num(cell.get("listing_cost_fen")) + _num(cell.get("first_cost_fen"))
    if old_cell is not None:
        t["due"] += _num(old_cell.get("due"))
        t["retained"] += _num(old_cell.get("retained"))
        t["eligible"] += max(0, _num(old_listed))
        t["cost"] += _num(old_cell.get("retain_cost_fen"))


def _load_priors(state, rows):
    """Load historical full-retention priors exactly once per cell."""
    for key, row in rows.items():
        s = _stat(state, key)
        if s.get("prior_loaded"):
            continue
        cases = max(0, _num(row.get("historical_cases")))
        retained = min(cases, max(0, _num(row.get("historical_retained"))))
        # Beta(1,1), with a modest extra weight when the hand-over sample is
        # empty.  Historical cases are not exchangeable with every current
        # case, hence the cap on their effective sample size.
        eff_cases = min(cases, 60)
        eff_retained = retained * (eff_cases / float(cases)) if cases else 0.0
        s["p_ret_num"] = 1.0 + eff_retained
        s["p_ret_den"] = 2.0 + eff_cases
        s["cont_num"] = 1.0 + eff_retained
        s["cont_den"] = 1.0 + max(1.0, eff_cases * 0.60)
        s["prior_loaded"] = True


def _prior_lift(base_per, p_ret, search_ratio):
    # A managed merchant is assumed to receive a modest operating lift.  The
    # coefficient is intentionally conservative; observed data replaces it.
    return base_per * (0.30 + 0.70 * p_ret) * _clamp(search_ratio, 0.70, 1.40)


def _process_receipt(state, observation, rows, cs_rows):
    receipt = observation.get("last_receipt")
    if not receipt:
        return
    week = _num(receipt.get("week"))
    if week in state["processed"]:
        return
    state["processed"].add(week)

    cells = receipt.get("cells", []) or []
    cell_by_key = {}
    for cell in cells:
        try:
            k = _key(int(cell.get("partner_id")), str(cell.get("sector")))
        except (TypeError, ValueError):
            continue
        cell_by_key[k] = cell

    # First update cumulative counts and cell-level conversion statistics.
    for k, cell in cell_by_key.items():
        s = _stat(state, k)
        listed = _num(cell.get("listed"))
        s["n"] += listed
        s["existing"] += _num(cell.get("existing"))
        s["first"] += _num(cell.get("first"))
        s["first_orders"] += _num(cell.get("first_orders"))
        s["due"] += _num(cell.get("due"))
        s["retained"] += _num(cell.get("retained"))
        s["p_first_num"] += _num(cell.get("first"))
        s["p_first_den"] += listed
        state["cohorts"].setdefault(week, {})[k] = {
            "listed": listed,
            "first": _num(cell.get("first")),
            "template": None,
        }
        s["managed_active"] = _num(cell.get("managed_active"))
        s["managed_orders"] = _num(cell.get("managed_orders"))
        s["pending"] = _num(cell.get("pending"))
        s["pending_active"] = _num(cell.get("pending_active"))
        s["pending_orders"] = _num(cell.get("pending_orders"))
        s["pending_paused"] = _num(cell.get("pending_paused"))
        s["helped"] += _num(cell.get("helped"))
        s["restored"] += _num(cell.get("restored"))
        s["paused"] += _num(cell.get("paused"))

        # Fill rate is measured against the capacity known when the offer was
        # made, not against a possibly changed current board value.
        offer = state["offers"].get(week, {}).get(k)
        if offer is not None:
            s["coach_days"] += _num(offer.get("coach_days"))
        if offer is not None and offer.get("places", 0) > 0:
            denom = max(1, min(offer["places"], offer.get("capacity", offer["places"])))
            fill = _clamp(listed / float(denom), 0.0, 1.0)
            old = s["fill"]
            s["fill"] = fill if old is None else 0.55 * old + 0.45 * fill
            if fill < 0.35:
                s["mult"] = _clamp(s["mult"] * 1.30, 0.60, 2.60)
            elif fill < 0.70:
                s["mult"] = _clamp(s["mult"] * 1.10, 0.60, 2.60)
            elif fill > 0.97 and offer["places"] >= 0.90 * max(1, offer.get("capacity", 0)):
                # A full take-up is evidence that the quote can be reduced only
                # when the offer exposed (almost) the provider's full capacity.
                # Early rounds deliberately ration places, so a full ration is
                # censored evidence and must not trigger a price cut.
                s["mult"] = _clamp(s["mult"] * 0.94, 0.60, 2.60)
            _update_template(state, offer.get("template"), offer["places"], cell)
            state["cohorts"][week][k]["template"] = offer.get("template")

        # Due/retained belongs to the offer made two weeks earlier.
        old_offer = state["offers"].get(week - 2, {}).get(k)
        old_cohort = state["cohorts"].get(week - 2, {}).get(k)
        if old_offer is not None and old_cohort is not None:
            old_listed = _num(old_cohort.get("listed"))
            due = min(old_listed, _num(cell.get("due")))
            retained = min(due, _num(cell.get("retained")))
            if old_listed > 0:
                # A retain award is paid only after three consecutive active
                # weeks.  Its unconditional probability is retained/listed,
                # not retained/due (the latter conditions on week-one use).
                s["p_ret_num"] += retained
                s["p_ret_den"] += old_listed
                s["cont_num"] += retained
                s["cont_den"] += due
            _update_template(state, old_offer.get("template"), 0, {}, cell, old_listed)

    # Update county-sector cumulative case counts and estimate the counterfactual
    # order rate from unmanaged merchants.  The current board's recent_orders
    # is the actual order count for the receipt week.
    for csk, row in cs_rows.items():
        c = state["cs"].get(csk)
        if c is None:
            c = {"n": 0, "base": None, "initial": None, "search": None}
            state["cs"][csk] = c
        managed = 0
        managed_active = 0
        managed_existing = 0
        for k, cell in cell_by_key.items():
            # county is recoverable from the partner id convention.
            try:
                pid = int(k.split(":", 1)[0])
            except (TypeError, ValueError):
                continue
            county = (pid + 1) // 2
            if _cs_key(county, k.split(":", 1)[1]) == csk:
                managed += _num(cell.get("managed_orders"))
                managed_active += _num(cell.get("managed_active"))
                managed_existing += _stat(state, k)["existing"]
        actual = _num(row.get("recent_orders"))
        n = c["n"]
        # n is updated below from the cells; use the value before this receipt
        # only for the unmanaged denominator, then add the new cases.
        # ``managed_orders`` already contains this receipt's newly listed
        # cases, so they must also be removed from the unmanaged pool.  Using
        # the pre-receipt total here would overstate the baseline (and hence
        # understate lift) once a material share of the market is managed.
        listed_now = 0
        for k, cell in cell_by_key.items():
            try:
                pid = int(k.split(":", 1)[0])
            except (TypeError, ValueError):
                continue
            if _cs_key((pid + 1) // 2, k.split(":", 1)[1]) == csk:
                listed_now += _num(cell.get("listed"))
        denom = max(1, 300 - n - listed_now)
        unmanaged = max(0, actual - managed)
        estimate = unmanaged / float(denom)
        actual_active = _num(row.get("recent_active"))
        unmanaged_active = max(0, actual_active - managed_active)
        # Orders per active unmanaged merchant is the relevant counterfactual
        # for an existing merchant.  New merchants had no platform operation.
        if unmanaged_active >= 8:
            active_rate = unmanaged / float(unmanaged_active)
        else:
            active_rate = estimate * 1.60
        active_rate = _clamp(active_rate, 0.0, max(20.0, 4.0 * estimate))
        if c.get("active_rate") is None:
            c["active_rate"] = active_rate
        else:
            c["active_rate"] = 0.55 * c["active_rate"] + 0.45 * active_rate
        c["managed_existing"] = managed_existing
        if c["base"] is None:
            c["base"] = estimate
            c["initial"] = estimate
        else:
            # Unmanaged estimates become noisy when most merchants are managed.
            w = 0.55 if n < 180 else 0.25
            c["base"] = (1.0 - w) * c["base"] + w * estimate
        c["last_actual"] = actual
        c["last_managed"] = managed
        c["last_managed_active"] = managed_active

    # Add this receipt's listings to county-sector totals after the baseline
    # estimate, so the denominator used above is the pre-receipt pool.
    for k, cell in cell_by_key.items():
        try:
            pid = int(k.split(":", 1)[0])
        except (TypeError, ValueError):
            continue
        csk = _cs_key((pid + 1) // 2, k.split(":", 1)[1])
        c = state["cs"].setdefault(csk, {"n": 0, "base": None, "initial": None, "search": None})
        c["n"] += _num(cell.get("listed"))

    # Pooled county-sector lift is less noisy than either provider cell and is
    # used as the prior for subsequent provider-level estimates.
    for csk, c in state["cs"].items():
        total_n = 0
        total_existing = 0
        total_orders = 0
        for k, cell in cell_by_key.items():
            try:
                pid = int(k.split(":", 1)[0])
            except (TypeError, ValueError):
                continue
            if _cs_key((pid + 1) // 2, k.split(":", 1)[1]) != csk:
                continue
            st = _stat(state, k)
            total_n += st["n"]
            total_existing += min(st["n"], st["existing"])
            total_orders += _num(cell.get("managed_orders"))
        if total_n > 0 and c.get("base") is not None:
            pooled_obs = (total_orders - c["base"] * total_existing) / float(total_n)
            old_pooled = c.get("lift")
            if old_pooled is None:
                c["lift"] = pooled_obs
            else:
                c["lift"] = 0.50 * old_pooled + 0.50 * pooled_obs

    # Cell lift estimates use the baseline rate for the receipt week.  This is
    # deliberately shrunk: a single large order can otherwise dominate a cell.
    for k, cell in cell_by_key.items():
        s = _stat(state, k)
        try:
            pid = int(k.split(":", 1)[0])
        except (TypeError, ValueError):
            continue
        csk = _cs_key((pid + 1) // 2, k.split(":", 1)[1])
        c = state["cs"].get(csk)
        if c is None or s["n"] <= 0:
            continue
        base = c.get("base")
        if base is None:
            base = _num(cs_rows.get(csk, {}).get("recent_orders")) / 300.0
        active_rate = c.get("active_rate")
        if active_rate is None:
            active_rate = 1.60 * base
        # New merchants have zero counterfactual platform orders.  Existing
        # merchants are benchmarked against unmanaged active merchants.
        existing_cases = min(s["n"], s["existing"])
        observed = (_num(cell.get("managed_orders")) - base * existing_cases) / float(s["n"])
        p_ret = s["p_ret_num"] / max(1.0, s["p_ret_den"])
        existing_share = existing_cases / float(max(1, s["n"]))
        prior = (base * existing_share * 0.22 +
                 active_rate * (1.0 - existing_share) * 0.34)
        prior *= 0.55 + 0.45 * p_ret
        w = _clamp(s["n"] / float(s["n"] + 14.0), 0.05, 0.75)
        old = s["lift"]
        if old is None:
            s["lift"] = (1.0 - w) * prior + w * observed
        else:
            s["lift"] = (1.0 - w) * old + w * observed
        managed_per = _num(cell.get("managed_orders")) / float(max(1, s["n"]))
        if managed_per > 0.05:
            s["inc_frac"] = _clamp(s["lift"] / managed_per, 0.05, 1.0)

    # Coach efficacy is noisy, so use a bounded running estimate.
    for k, cell in cell_by_key.items():
        s = _stat(state, k)
        helped = _num(cell.get("helped"))
        if helped > 0:
            eff = 0.30 + 0.60 * (_num(cell.get("restored")) / float(helped))
            eff = _clamp(eff, 0.10, 0.90)
            s["coach_eff"] = 0.60 * s["coach_eff"] + 0.40 * eff


def _template_score(state, idx):
    t = _template_stat(state, idx)
    n = t["listed"]
    if n <= 0:
        return None
    fill = n / float(max(1, t["places"]))
    first_rate = t["first"] / float(n)
    first_orders = t["first_orders"] / float(n)
    ret_rate = (t["retained"] / float(t["eligible"])) if t["eligible"] else 0.0
    cost = t["cost"] / float(n)
    # Orders and retained cases are valuable; the scale is in fen.
    signal = first_orders + 2.2 * ret_rate + 0.35 * first_rate
    score = fill * (640.0 * signal - cost)
    return score


def _choose_template(state, key, round_no, p_first, p_ret, existing_rate, index):
    """Use the retention-only package.

    The package is converted to a nominal retain amount using the estimated
    unconditional three-week retention probability.  ``_components`` adds a
    guaranteed listing amount only when that probability is too low for the
    contingent quote to carry the intended expected value.
    """
    return 0


def _components(template, target, p_first, p_ret):
    """Return integer (listing, first, retain) amounts.

    target is an expected-value target.  The nominal contingent amounts are
    obtained by dividing by their estimated probabilities, then capped; any
    shortfall is put into the guaranteed listing amount.
    """
    w_l, w_f, w_r = _TEMPLATES[template]
    target = target * _TARGET_SCALE
    p_first = _clamp(p_first, 0.20, 0.95)
    p_ret = _clamp(p_ret, 0.10, 0.90)
    listing = target * w_l
    first = target * w_f / p_first
    retain = target * w_r / p_ret
    first = min(first, 2.5 * target)
    retain = min(retain, _RETAIN_CAP * target)
    expected = listing + p_first * first + p_ret * retain
    if expected < target:
        # A low estimated retention probability makes a retention-only package
        # too cheap in expected value; fill the gap with a guaranteed amount.
        listing += target - expected
    # Do not add a guaranteed floor: when the contingent quote already carries
    # the intended expected value, any listing amount merely subsidises weak
    # cases and weakens the retention incentive.
    return int(max(0, round(listing))), int(max(0, round(first))), int(max(0, round(retain)))


def _expected_cost(components, p_first, p_ret):
    return components[0] + _clamp(p_first, 0.0, 1.0) * components[1] + _clamp(p_ret, 0.0, 1.0) * components[2]


def _make_row(pid, sector, places, components, coach_days):
    row = {"partner_id": int(pid), "sector": str(sector)}
    if places > 0:
        row["places"] = int(places)
        row["listing_fen"] = int(components[0])
        row["first_fen"] = int(components[1])
        row["retain_fen"] = int(components[2])
    if coach_days > 0:
        row["coach_days"] = int(coach_days)
    return row


def _reserve(rows, coach_day_fen):
    total = 0
    for row in rows:
        total += _num(row.get("places")) * (
            _num(row.get("listing_fen")) + _num(row.get("first_fen")) + _num(row.get("retain_fen"))
        )
        total += _num(row.get("coach_days")) * coach_day_fen
    return total


def _safe_rows(rows, available, coach_day_fen):
    """Make the action feasible without ever emitting a fractional value."""
    rows = [dict(r) for r in rows if r.get("places", 0) > 0 or r.get("coach_days", 0) > 0]
    if not rows:
        return []
    available = max(0, _num(available))
    coach_day_fen = max(0, _num(coach_day_fen))

    # First remove coach days, starting with the least valuable rows.  The
    # caller has already ordered rows by priority, so remove from the end.
    guard = 0
    while _reserve(rows, coach_day_fen) > available and guard < 10000:
        guard += 1
        changed = False
        for row in reversed(rows):
            if row.get("coach_days", 0) > 0:
                row["coach_days"] -= 1
                changed = True
                break
        if changed:
            continue
        # Then reduce places, again from the low-priority end.
        for row in reversed(rows):
            if row.get("places", 0) > 0:
                row["places"] -= 1
                changed = True
                break
        if not changed:
            break

    # If reward amounts themselves are too large, scale them down.  This is
    # normally unnecessary, but protects against a very small available pool.
    total = _reserve(rows, coach_day_fen)
    if total > available:
        factor = available / float(total) if total else 0.0
        for row in rows:
            for field in ("listing_fen", "first_fen", "retain_fen"):
                if field in row:
                    row[field] = int(math.floor(row[field] * factor))
        # A final integer cleanup, including coach days if needed.
        guard = 0
        while _reserve(rows, coach_day_fen) > available and guard < 10000:
            guard += 1
            changed = False
            for row in reversed(rows):
                if row.get("coach_days", 0) > 0:
                    row["coach_days"] -= 1
                    changed = True
                    break
            if changed:
                continue
            for row in reversed(rows):
                if row.get("places", 0) > 0:
                    row["places"] -= 1
                    changed = True
                    break
            if not changed:
                break

    # Drop empty rows and strip zero reward fields only when there are no places.
    result = []
    for row in rows:
        if row.get("places", 0) <= 0:
            row.pop("places", None)
            row.pop("listing_fen", None)
            row.pop("first_fen", None)
            row.pop("retain_fen", None)
        if row.get("coach_days", 0) <= 0:
            row.pop("coach_days", None)
        if len(row) > 2:
            result.append(row)
    return result


def _search_ratio(state, csk, row):
    current = _num(row.get("search_index"))
    previous = state["last_search"].get(csk)
    if previous is None or previous <= 0 or current <= 0:
        return 1.0
    return _clamp(current / float(previous), 0.70, 1.40)


def _base_rate(state, csk, row):
    """Counterfactual orders per unmanaged merchant (all merchants)."""
    c = state["cs"].get(csk)
    recent = _num(row.get("recent_orders")) / 300.0
    if c is None or c.get("base") is None:
        return max(0.0, recent)
    b = c["base"]
    if recent > 0:
        # The raw market rate includes managed merchants and therefore moves
        # after intervention; use it only as a broad sanity envelope.
        b = _clamp(b, 0.20 * recent, 3.00 * recent)
    return max(0.0, b)


def _active_rate(state, csk, row):
    """Counterfactual orders per active unmanaged merchant."""
    c = state["cs"].get(csk)
    base = _base_rate(state, csk, row)
    if c is None or c.get("active_rate") is None:
        active = _num(row.get("recent_active"))
        orders = _num(row.get("recent_orders"))
        if active > 0:
            return max(0.0, orders / float(active))
        return 1.60 * base
    return max(0.0, c["active_rate"])


def _coach_plan(state, observation, rows, cs_rows, round_no, available, coach_day_fen):
    """Allocate mentor days only when direct evidence supports their cost.

    ``restored`` is reported as restoration through mentoring, so the useful
    causal rate is restored / helped (not restored / coach day).  Prevention
    and team-training effects are not observable at case level and are hence
    deliberately represented only by a small option-value term.
    """
    receipt = observation.get("last_receipt") or {}
    cells = receipt.get("cells", []) or []
    margin = max(0, _num(observation.get("service_fee_fen"), 740) -
                 _num(observation.get("order_cost_fen"), 100))
    horizon = max(1, 15 - round_no)
    plan = {}

    # Minimal exploration: one training day in round 1 and one continuation
    # day in round 2.  This bounds the information cost at two days in total.
    if round_no == 1:
        ranked = []
        for key, row in rows.items():
            hist = _num(row.get("historical_cases"))
            hret = _num(row.get("historical_retained"))
            quality = hret / float(max(1, hist))
            demand = _num(row.get("recent_orders")) / 300.0
            ranked.append((quality * 2.0 + demand, key))
        ranked.sort(reverse=True)
        if ranked:
            plan[ranked[0][1]] = 1
        return plan

    if round_no == 2:
        ranked = []
        for cell in cells:
            pending = _num(cell.get("pending"))
            if pending <= 0:
                continue
            try:
                key = _key(int(cell.get("partner_id")), str(cell.get("sector")))
            except (TypeError, ValueError):
                continue
            st = _stat(state, key)
            lift = st.get("lift")
            if lift is None:
                lift = 0.25
            ranked.append((min(14, pending) * max(0.05, lift), key))
        ranked.sort(reverse=True)
        if ranked:
            plan[ranked[0][1]] = 1
        return plan

    candidates = []
    for cell in cells:
        try:
            pid = int(cell.get("partner_id"))
            sector = str(cell.get("sector"))
        except (TypeError, ValueError):
            continue
        key = _key(pid, sector)
        st = _stat(state, key)
        pending = _num(cell.get("pending"))
        helped = max(0, st.get("helped", 0))
        restored = max(0, st.get("restored", 0))
        if pending <= 0 or helped <= 0:
            continue
        lift = st.get("lift")
        if lift is None:
            lift = 0.25
        # Beta(0.25,2.75): pessimistic until direct restorations are observed.
        restore_rate = (restored + 0.25) / float(helped + 3.0)
        direct = min(14.0, pending) * restore_rate * max(0.05, lift)
        # Small allowance for prevention/training; never enough by itself to
        # justify a day without meaningful direct restoration evidence.
        option = 0.10 * min(14.0, pending) * max(0.05, lift)
        value = (direct + option) * horizon * margin
        if st.get("coach_days", 0) >= 3 and restored == 0:
            continue
        candidates.append((value, key))

    candidates.sort(reverse=True)
    budget = 2
    for value, key in candidates:
        # Require a 50% safety margin over the contractual day price.
        if value <= 1.50 * coach_day_fen:
            break
        plan[key] = 1
        budget -= 1
        if budget <= 0:
            break
    return plan


def _decide(observation):
    """Internal implementation of the weekly policy."""
    global _STATE
    if not isinstance(observation, dict):
        return {}
    round_no = _num(observation.get("round"), 1)
    if _STATE is None or round_no <= _STATE.get("last_round", 0):
        _STATE = _new_state()
    state = _STATE
    rows, cs_rows = _board_maps(observation)

    # Historical samples are priors, so load them before updating with the
    # receipt belonging to the previous week.
    _load_priors(state, rows)
    # Learn from the previous week's receipt before making the new offer.
    _process_receipt(state, observation, rows, cs_rows)
    state["last_round"] = round_no

    available = max(0, _num(observation.get("available_fen")))
    coach_day_fen = max(0, _num(observation.get("coach_day_fen"), 80000))
    coach_days_total = max(0, min(20, _num(observation.get("coach_days"), 20)))
    margin = max(0, _num(observation.get("service_fee_fen"), 740) - _num(observation.get("order_cost_fen"), 100))
    horizon = max(1, 15 - round_no)

    # Remaining merchants are tracked per county-sector.  The project covers
    # 300 merchants in each such market.
    remaining = {}
    for csk in cs_rows:
        c = state["cs"].get(csk)
        remaining[csk] = max(0, 300 - (c.get("n", 0) if c else 0))

    candidates = []
    index = 0
    for k, row in rows.items():
        pid = _num(row.get("partner_id"))
        sector = str(row.get("sector"))
        county = _num(row.get("county_id"), (pid + 1) // 2)
        csk = _cs_key(county, sector)
        s = _stat(state, k)
        # Historical retention is a useful prior; the observed counts update
        # it through the beta-style numerators above.
        h_cases = max(0, _num(row.get("historical_cases")))
        h_ret = max(0, _num(row.get("historical_retained")))
        p_first = s["p_first_num"] / max(1.0, s["p_first_den"])
        p_ret = s["p_ret_num"] / max(1.0, s["p_ret_den"])
        existing_rate = (s["existing"] / float(s["n"])) if s["n"] else 0.0

        cap = max(0, _num(row.get("declared_capacity")))
        cap = min(cap, remaining.get(csk, 0))
        if cap <= 0:
            index += 1
            continue

        base = _base_rate(state, csk, row)
        active_base = _active_rate(state, csk, row)
        ratio = _search_ratio(state, csk, row)
        if s["n"] > 0:
            existing_share = min(1.0, s["existing"] / float(s["n"]))
        else:
            # Before any case is observed, use a neutral mix.  The first
            # receipt immediately replaces it with the actual mix.
            existing_share = 0.50
        structural = (base * existing_share * 0.22 +
                      active_base * (1.0 - existing_share) * 0.34)
        structural *= 0.55 + 0.45 * p_ret
        pooled = state["cs"].get(csk, {}).get("lift")
        if pooled is None:
            prior = structural
        else:
            prior = 0.55 * max(0.0, pooled) + 0.45 * structural
        prior *= _clamp(ratio, 0.80, 1.25)
        lift = s.get("lift")
        if lift is None:
            lift = prior
        else:
            # More cases make the cell estimate more trustworthy.
            w = _clamp(s["n"] / float(s["n"] + 10.0), 0.0, 0.85)
            lift = (1.0 - w) * prior + w * lift
        # A negative observed lift is informative, but do not let a noisy
        # first observation make the policy permanently pessimistic.
        lift = max(0.0, lift)
        gross = margin * lift * horizon

        rival = _num(row.get("rival_offer_fen"))
        anchor = rival if rival > 0 else 3000
        rival_listed = _num(row.get("rival_listed"))
        competition = 1.0 + 0.12 * _clamp(rival_listed / float(max(1, cap)), 0.0, 1.0)
        target = anchor * competition * s.get("mult", 1.0)

        template = _choose_template(state, k, round_no, p_first, p_ret, existing_rate, index)
        components = _components(template, target, p_first, p_ret)
        expected_cost = _expected_cost(components, p_first, p_ret)

        # Keep expected reward cost below estimated gross value.  During the
        # first two rounds allow a small, explicitly bounded exploration even
        # when the prior is uncertain.
        if gross > 0:
            value_cap = 0.90 * gross
        else:
            value_cap = 0.0
        if round_no <= 2:
            value_cap = max(value_cap, 0.55 * anchor)
        if expected_cost > value_cap and value_cap > 0:
            # Scale the already constructed package directly.  Calling
            # _components again would apply _TARGET_SCALE a second time and
            # could make the offer unnecessarily unattractive.
            scale = value_cap / float(expected_cost)
            components = tuple(int(math.floor(x * scale)) for x in components)
            expected_cost = _expected_cost(components, p_first, p_ret)

        net = gross - expected_cost
        positive = net > 0.0
        if round_no == 1:
            frac = 0.22 + 0.25 * p_ret
            places = max(2, int(math.ceil(cap * frac)))
        elif positive:
            confidence = _clamp(0.35 + s["n"] / 22.0, 0.35, 1.0)
            places = max(1, int(math.ceil(cap * confidence)))
        elif round_no <= 3:
            places = 1
        else:
            places = 0
        places = min(places, cap)

        # A cell with a very poor observed lift should not consume a large
        # amount of scarce market inventory.
        if s["n"] >= 8 and lift < 0.12 * max(base, 0.05):
            places = min(places, 1 if round_no <= 4 else 0)

        score = net
        if not positive:
            score = -1.0e12 + net
        candidates.append({
            "key": k,
            "pid": pid,
            "sector": sector,
            "csk": csk,
            "places": places,
            "components": components,
            "template": template,
            "capacity": cap,
            "score": score,
            "positive": positive,
            "net": net,
        })
        index += 1

    # Allocate scarce county-sector inventory to the best cells first.  The
    # candidates are already capped by each cell's capacity.
    candidates.sort(key=lambda x: (x["score"], x["net"]), reverse=True)
    chosen = []
    for c in candidates:
        if c["places"] <= 0:
            continue
        left = remaining.get(c["csk"], 0)
        if left <= 0:
            continue
        c["places"] = min(c["places"], left)
        remaining[c["csk"]] = left - c["places"]
        chosen.append(c)

    # Mentor days are planned after the case allocation, but are independent
    # of it: a row may contain only coach_days.
    coach_plan = _coach_plan(state, observation, rows, cs_rows, round_no, available, coach_day_fen)
    coach_plan = {k: v for k, v in coach_plan.items() if v > 0}
    # Respect the opening report's total even if a malformed observation has
    # a smaller value than the constant in the contract.
    total_coach = sum(coach_plan.values())
    if total_coach > coach_days_total:
        for k in list(coach_plan.keys())[::-1]:
            while coach_plan[k] > 0 and total_coach > coach_days_total:
                coach_plan[k] -= 1
                total_coach -= 1

    row_by_key = {}
    for c in chosen:
        row_by_key[c["key"]] = _make_row(c["pid"], c["sector"], c["places"], c["components"], 0)
    for k, days in coach_plan.items():
        if k in row_by_key:
            row_by_key[k]["coach_days"] = int(days)
        else:
            # Recover partner/sector from the board key.
            row = rows.get(k)
            if row is None:
                continue
            row_by_key[k] = _make_row(_num(row.get("partner_id")), str(row.get("sector")), 0, (0, 0, 0), int(days))

    # Preserve priority order for the feasibility reducer.
    ordered = []
    for c in candidates:
        if c["key"] in row_by_key:
            ordered.append(row_by_key.pop(c["key"]))
    for row in row_by_key.values():
        ordered.append(row)

    # Do not commit all available cash to reservations: retaining a cushion
    # protects later weeks when retain awards are still outstanding.
    reserve_budget = int(available * 0.86)
    ordered = _safe_rows(ordered, reserve_budget, coach_day_fen)

    # Save the exact offer for next week's learning.  This is done after the
    # reducer so fill-rate statistics use what was actually submitted.
    this_offers = {}
    for row in ordered:
        k = _key(row.get("partner_id"), row.get("sector"))
        this_offers[k] = {
            "places": _num(row.get("places")),
            "capacity": _num(rows.get(k, {}).get("declared_capacity")),
            "coach_days": _num(row.get("coach_days")),
            "template": None,
        }
    # Match templates by key from the candidate list.
    for c in candidates:
        if c["key"] in this_offers:
            this_offers[c["key"]]["template"] = c["template"]
    state["offers"][round_no] = this_offers
    state["last_action"] = {"offers": ordered}

    # Remember this week's search index for next week's receipt matching.
    for csk, row in cs_rows.items():
        state["last_search"][csk] = _num(row.get("search_index"))
    state["last_board"] = {k: dict(v) for k, v in rows.items()}

    if not ordered:
        return {}
    return {"offers": ordered}


def _observation_valid(observation):
    """Validate the contract-critical shape before mutating policy state."""
    if not isinstance(observation, dict):
        return False
    for field in ("round", "available_fen", "coach_days", "coach_day_fen"):
        value = observation.get(field)
        if type(value) is not int or value < 0:
            return False
    if not (1 <= observation["round"] <= 12):
        return False
    board = observation.get("board")
    if not isinstance(board, list) or len(board) != 16:
        return False
    seen = set()
    for row in board:
        if not isinstance(row, dict):
            return False
        pid = row.get("partner_id")
        county = row.get("county_id")
        sector = row.get("sector")
        if type(pid) is not int or not (1 <= pid <= 8):
            return False
        if type(county) is not int or not (1 <= county <= 4):
            return False
        if sector not in ("dining", "leisure"):
            return False
        key = (pid, sector)
        if key in seen:
            return False
        seen.add(key)
    receipt = observation.get("last_receipt")
    if receipt is not None and not isinstance(receipt, dict):
        return False
    return True


def decide(observation):
    """Return one contract-valid Action.

    A malformed or unexpectedly shaped report must never turn into an invalid
    market delivery.  The fallback is the explicitly legal empty action.
    """
    try:
        if not _observation_valid(observation):
            return {}
        action = _decide(observation)
        # Validate the invariants that can be checked locally.  This also
        # protects against a future change accidentally returning a float or
        # an unknown field.
        if not isinstance(action, dict):
            return {}
        offers = action.get("offers", [])
        if not isinstance(offers, list) or len(offers) > 16:
            return {}
        allowed = {"partner_id", "sector", "places", "listing_fen",
                   "first_fen", "retain_fen", "coach_days"}
        seen = set()
        for row in offers:
            if not isinstance(row, dict) or not set(row).issubset(allowed):
                return {}
            if type(row.get("partner_id")) is not int or row.get("sector") not in ("dining", "leisure"):
                return {}
            key = (row["partner_id"], row["sector"])
            if key in seen:
                return {}
            seen.add(key)
            for field in ("places", "listing_fen", "first_fen", "retain_fen", "coach_days"):
                if field in row and (type(row[field]) is not int or row[field] < 0):
                    return {}
        available = max(0, _num(observation.get("available_fen")))
        coach_limit = max(0, _num(observation.get("coach_days"), 20))
        coach_price = max(0, _num(observation.get("coach_day_fen"), 80000))
        reserve = 0
        coach_total = 0
        for row in offers:
            pid = row["partner_id"]
            if pid < 1 or pid > 8:
                return {}
            places = row.get("places", 0)
            reserve += places * (row.get("listing_fen", 0) +
                                 row.get("first_fen", 0) +
                                 row.get("retain_fen", 0))
            coach_total += row.get("coach_days", 0)
            reserve += row.get("coach_days", 0) * coach_price
        if coach_total > coach_limit or reserve > available:
            return {}
        return action
    except Exception:
        return {}
