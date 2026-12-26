"""Adaptive county service-provider strategy (standard library only)."""

_S = {}


def _reset():
    global _S
    _S = {
        "last_round": 0,
        "stats": {},
        "ratios": {},
        "group_listed": {},
        "previous": {},
        "last_board": {},
        "last_receipt": None,
    }


def _num(x, default=0):
    return x if isinstance(x, int) and not isinstance(x, bool) else default


def _key(partner, sector):
    return (int(partner), str(sector))


def _cell_stats(key):
    return _S["stats"].setdefault(key, {
        "listed": 0, "existing": 0, "first": 0, "due": 0,
        "retained": 0, "orders": 0, "active": 0, "helped": 0,
        "attempts": 0, "failures": 0,
    })


def _process_receipt(obs):
    """Update response, quality, stock and order histories exactly once."""
    receipt = obs.get("last_receipt")
    if not isinstance(receipt, dict):
        return
    week = _num(receipt.get("week"), -1)
    if week != _S["last_round"] or week == _S.get("processed_week"):
        return
    old_board = _S["last_board"]
    response = []
    for c in receipt.get("cells", []):
        if not isinstance(c, dict):
            continue
        key = _key(c.get("partner_id", 0), c.get("sector", ""))
        st = _cell_stats(key)
        listed = max(0, _num(c.get("listed")))
        st["listed"] += listed
        st["existing"] += max(0, _num(c.get("existing")))
        st["first"] += max(0, _num(c.get("first")))
        st["due"] += max(0, _num(c.get("due")))
        st["retained"] += max(0, _num(c.get("retained")))
        st["orders"] += max(0, _num(c.get("managed_orders")))
        st["active"] += max(0, _num(c.get("managed_active")))
        st["helped"] += max(0, _num(c.get("helped")))
        prev = _S["previous"].get(key)
        b = old_board.get(key, {})
        if b:
            g = (b.get("county_id"), b.get("sector"))
            _S["group_listed"][g] = _S["group_listed"].get(g, 0) + listed
        if prev and prev.get("cap", 0) > 0:
            st["attempts"] += 1
            util = min(1.0, listed / float(max(1, prev["cap"])))
            response.append(util)
            ratio = _S["ratios"].get(key, prev.get("ratio", 1.15))
            # Move cautiously after success, and more quickly after rejection.
            if util >= 0.96:
                ratio *= 0.975
                st["failures"] = 0
            elif util >= 0.82:
                ratio *= 0.995
                st["failures"] = 0
            elif util >= 0.55:
                ratio *= 1.065
                st["failures"] = 0
            elif util >= 0.25:
                ratio *= 1.14
                st["failures"] += 1
            else:
                ratio *= 1.24
                st["failures"] += 1
            _S["ratios"][key] = min(1.85, max(0.78, ratio))
    # A market-wide shock (e.g. a rival campaign) is also learned promptly.
    if response:
        avg = sum(response) / len(response)
        if avg < 0.42:
            for k in _S["ratios"]:
                _S["ratios"][k] = min(1.85, _S["ratios"][k] * 1.035)
        elif avg > 0.97:
            for k in _S["ratios"]:
                _S["ratios"][k] = max(0.78, _S["ratios"][k] * 0.99)
    _S["last_receipt"] = receipt
    _S["processed_week"] = week


def _quality(board_row, st):
    cases = max(0, _num(board_row.get("historical_cases")))
    retained = max(0, _num(board_row.get("historical_retained")))
    # Historical three-week retention is the best prior for provider quality.
    historical_q = (retained + 2.0) / (cases + 4.0)
    realized_q = (st["retained"] + 2.0) / (st["due"] + 4.0)
    realized_weight = st["due"] / float(st["due"] + 30.0)
    q = historical_q * (1.0 - realized_weight) + realized_q * realized_weight
    pfirst = (st["first"] + 6.5) / (st["listed"] + 10.0)
    pret_cond = realized_q
    return min(0.95, max(0.03, q)), min(0.98, max(0.05, pfirst)), min(0.98, max(0.03, pret_cond))


def _group_uplift(obs, row, st, q):
    """Estimate managed-minus-unmanaged orders per merchant per week."""
    g = (row.get("county_id"), row.get("sector"))
    recent = max(0, _num(row.get("recent_orders")))
    base_all = recent / 300.0
    prior = max(0.10, base_all * (0.60 + 0.60 * q) + 0.06)
    m = _S["group_listed"].get(g, 0)
    receipt = _S.get("last_receipt")
    if not receipt or m < 4 or m >= 285:
        return prior
    managed = 0
    for c in receipt.get("cells", []):
        if not isinstance(c, dict):
            continue
        partner = _num(c.get("partner_id"))
        # Partner ids map directly to counties; this also avoids relying on
        # duplicate county totals in the two board rows.
        county = (partner + 1) // 2
        if (county, c.get("sector")) == g:
            managed += max(0, _num(c.get("managed_orders")))
    n = 300 - m
    unmanaged = max(0, recent - managed)
    base = unmanaged / float(max(1, n))
    observed = managed / float(m) - base
    # Shrink noisy early contrasts toward the demand/quality prior.
    estimate = (m * observed + 15.0 * prior) / (m + 15.0)
    return max(0.03, min(4.0 * prior + 1.0, estimate))


def _decide_impl(observation):
    """Construct this week's action from a well-formed observation."""
    global _S
    if not isinstance(observation, dict):
        return {"offers": []}
    rnd = _num(observation.get("round"), 1)
    if not _S or rnd == 1 or rnd <= _S.get("last_round", 0):
        _reset()
    _process_receipt(observation)

    board = [b for b in observation.get("board", []) if isinstance(b, dict)]
    current = {}
    for b in board:
        current[_key(b.get("partner_id", 0), b.get("sector", ""))] = b
    available = max(0, _num(observation.get("available_fen")))
    weekly_cost = max(0, _num(observation.get("weekly_cost_fen")))
    coach_price = max(0, _num(observation.get("coach_day_fen")))
    coach_limit = min(20, max(0, _num(observation.get("coach_days"))))

    candidates = []
    caps = {}
    for b in board:
        partner = _num(b.get("partner_id"))
        sector = b.get("sector")
        if partner < 1 or partner > 8 or sector not in ("dining", "leisure"):
            continue
        key = _key(partner, sector)
        st = _cell_stats(key)
        q, pfirst, pret = _quality(b, st)
        g = (b.get("county_id"), sector)
        remaining = max(0, 300 - _S["group_listed"].get(g, 0))
        declared = max(0, _num(b.get("declared_capacity")))
        cap = min(declared, remaining)
        if rnd == 1:
            cap = min(cap, max(5, declared // 4))
        rival = max(0, _num(b.get("rival_offer_fen")))
        uplift = _group_uplift(observation, b, st, q)
        weeks = max(1, 15 - rnd)  # current week through week 14
        # A newly listed merchant needs operating time to repay its award.
        # The final cohorts consequently receive a much stricter value test.
        effective_weeks = 1.0 + 0.78 * (weeks - 1)
        existing_share = st["existing"] / float(max(1, st["listed"]))
        # Existing stores already have organic platform sales, so their
        # incremental contribution is discounted in the value calculation.
        stock_factor = 1.0 - 0.35 * existing_share
        lifetime_value = int(640.0 * uplift * effective_weeks * stock_factor)
        ratio = _S["ratios"].get(key)
        if ratio is None:
            # Small deterministic dispersion identifies the acceptance curve.
            ratio = 1.08 + 0.04 * ((partner + (sector == "leisure")) % 4)
            _S["ratios"][key] = ratio
        if _num(b.get("rival_listed")) > declared * 2 and declared > 0:
            ratio = min(1.85, ratio + 0.025)
        total = min(9007199254740991, int(round(rival * ratio))) if rival else 0
        # About half is guaranteed; meaningful conditional payments reward
        # first-week execution and sustained follow-up without paying their
        # full nominal amount on every case.
        listing = int(total * 0.40)
        first = int(total * 0.25)
        retain = max(0, total - listing - first)
        expected_cost = listing + pfirst * first + pfirst * pret * retain
        net = lifetime_value - expected_cost
        # Do not buy cases whose likely entire lifetime cannot cover their
        # expected reward. Early cuts are lenient to preserve exploration.
        threshold = 0.80 if rnd <= 2 else (1.05 if rnd < 10 else 1.20)
        viable = cap > 0 and (expected_cost <= 1 or lifetime_value >= threshold * expected_cost)
        if rival == 0 and cap > 0:
            viable = True
        if st["failures"] >= 3 and ratio >= 1.80:
            cap = min(cap, max(4, declared // 4))
        caps[key] = cap if viable else 0
        demand = _num(b.get("search_index"), 0)
        priority = net / float(max(1000, rival)) + 0.00001 * demand
        candidates.append({
            "key": key, "row": b, "cap": caps[key], "listing": listing,
            "first": first, "retain": retain, "ratio": ratio,
            "value": lifetime_value, "cost": expected_cost, "net": net,
            "priority": priority, "q": q, "uplift": uplift,
        })

    # Bounded cold-start experiments prevent a conservative prior from
    # permanently hiding a high-uplift market. Test only one provider per
    # county/industry and let subsequent observed orders drive expansion.
    if rnd == 1:
        explore_groups = {}
        for c in candidates:
            g = (c["row"].get("county_id"), c["row"]["sector"])
            explore_groups.setdefault(g, []).append(c)
        for group_cells in explore_groups.values():
            usable = [c for c in group_cells if _num(c["row"].get("declared_capacity")) > 0]
            if not usable:
                continue
            affordable = [c for c in usable if c["listing"] + c["first"] + c["retain"] <= max(1, available // 32)]
            pool = affordable if affordable else usable
            best = max(pool, key=lambda c: (c["q"], -c["cost"]))
            best["cap"] = max(best["cap"], min(12, _num(best["row"].get("declared_capacity"))))

    receipt = _S.get("last_receipt") or {}
    pending_by_key = {}
    for c in receipt.get("cells", []):
        if isinstance(c, dict):
            pending_by_key[_key(c.get("partner_id", 0), c.get("sector", ""))] = c

    # Allocate integer coaching days. Pending merchants come first; a small
    # remainder is batched until a day can cover enough merchants to pay for
    # itself. Leftover days train teams that are actually listing this week.
    coach = {c["key"]: 0 for c in candidates}
    wanted = {}
    coach_score = {}
    by_key = {c["key"]: c for c in candidates}
    min_remainder = 4 if rnd <= 8 else 7
    for key, c in pending_by_key.items():
        pending = max(0, _num(c.get("pending")))
        if pending < min_remainder or key not in coach:
            continue
        full, rem = divmod(pending, 14)
        days = full + (1 if rem >= min_remainder else 0)
        if days <= 0:
            continue
        paused = max(0, _num(c.get("pending_paused")))
        active = max(0, _num(c.get("pending_active")))
        orders = max(0, _num(c.get("pending_orders")))
        cand = by_key.get(key)
        uplift = cand["uplift"] if cand else 0.4
        # A coach day is worthwhile only if the orders it preserves over the
        # remaining operating weeks can repay coach_day_fen / 14 per store.
        weekly_orders = max(min(orders / float(max(1, pending)), 1.35 * uplift), 0.35 * uplift)
        remaining_weeks = max(1, 15 - rnd)
        merchant_value = 640.0 * weekly_orders * remaining_weeks
        merchant_value *= 1.0 + 0.35 * paused / float(max(1, pending))
        if merchant_value < 1.15 * coach_price / 14.0:
            continue
        wanted[key] = days
        value = merchant_value * min(pending, days * 14)
        coach_score[key] = value * (1.0 + 0.10 * paused + 0.01 * max(0, pending - active))

    days_left = coach_limit
    # First day for each cohort, then subsequent days: prevents one large
    # county from consuming the entire project-wide coaching pool.
    for pass_no in range(8):
        keys = sorted(wanted, key=lambda k: coach_score.get(k, 0), reverse=True)
        changed = False
        for key in keys:
            if days_left <= 0:
                break
            if coach.get(key, 0) < wanted[key] and coach.get(key, 0) == pass_no:
                coach[key] += 1
                days_left -= 1
                changed = True
        if not changed:
            break

    if days_left > 0:
        training = []
        training.sort(key=lambda c: (c["value"] * (0.7 + c["q"]), c["net"]), reverse=True)
        # One team-training day per active cell is a measured alternative to
        # leaving capacity idle; do not assign unlimited, unverifiable days.
        for c in training:
            if days_left <= 0:
                break
            key = c["key"]
            if coach.get(key, 0) == 0:
                coach[key] = 1
                days_left -= 1

    # Cash is checked exactly using the contractual full-nominal reserve.
    # Keep fixed fees and a small operating buffer outside new commitments.
    reserve_limit = max(0, available - weekly_cost - 100000)
    coach_total = sum(coach.values()) * coach_price
    if coach_total > reserve_limit and coach_price > 0:
        allowed = reserve_limit // coach_price
        for key in sorted(coach, key=lambda k: coach_score.get(k, 0)):
            while coach[key] > 0 and sum(coach.values()) > allowed:
                coach[key] -= 1
        coach_total = sum(coach.values()) * coach_price
    reserve_limit -= coach_total
    # Avoid committing essentially all cash to retained-award holds.
    offer_budget = min(reserve_limit, int(available * 0.68))

    # Enforce the 300-merchant stock jointly across both providers in a
    # county/industry. Per-cell caps alone could otherwise double-count the
    # same remaining stock and distort subsequent response learning.
    group_caps = {}
    for c in candidates:
        g = (c["row"].get("county_id"), c["row"]["sector"])
        group_caps[g] = group_caps.get(g, 0) + c["cap"]
    for g, total_cap in group_caps.items():
        remaining_group = max(0, 300 - _S["group_listed"].get(g, 0))
        if total_cap <= remaining_group:
            continue
        members = [c for c in candidates if (c["row"].get("county_id"), c["row"]["sector"]) == g]
        members.sort(key=lambda c: (c["priority"], c["value"]), reverse=True)
        left = remaining_group
        for c in members:
            c["cap"] = min(c["cap"], left)
            left -= c["cap"]

    accepted = {}
    # Higher expected net contribution gets first claim if cash ever binds.
    for c in sorted(candidates, key=lambda x: (x["priority"], x["value"]), reverse=True):
        key = c["key"]
        cap = c["cap"]
        unit = c["listing"] + c["first"] + c["retain"]
        if cap <= 0:
            accepted[key] = 0
            continue
        if unit <= 0:
            places = cap
        else:
            places = min(cap, offer_budget // unit)
            offer_budget -= places * unit
        accepted[key] = int(max(0, places))

    offers = []
    previous = {}
    for c in candidates:
        key = c["key"]
        places = accepted.get(key, 0)
        cd = int(coach.get(key, 0))
        if places <= 0 and cd <= 0:
            continue
        # Coaching-only rows must not carry a nominal reward commitment.
        listing = c["listing"] if places else 0
        first = c["first"] if places else 0
        retain = c["retain"] if places else 0
        offers.append({
            "partner_id": int(key[0]), "sector": key[1],
            "places": int(places), "listing_fen": int(listing),
            "first_fen": int(first), "retain_fen": int(retain),
            "coach_days": cd,
        })
        previous[key] = {"cap": min(places, c["cap"]),
                         "declared": min(places, max(0, _num(c["row"].get("declared_capacity")))),
                         "ratio": c["ratio"],
                         "rival": _num(c["row"].get("rival_offer_fen"))}

    _S["previous"] = previous
    _S["last_board"] = current
    _S["last_round"] = rnd
    return {"offers": offers}


def decide(observation):
    """Public entry point; malformed optional data must not void a market."""
    try:
        return _decide_impl(observation)
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
        return {"offers": []}
