"""Adaptive two-sided incentive strategy for the city operations task.

Only the Python standard library is used.  All monetary values are fen.
The model deliberately values *incremental* completed trips, rather than
raw completed trips: an incentive paid on baseline trips is otherwise easy
to mistake for profitable growth.
"""
import math

_ZONES = ("residential", "business", "hub")
_SLOTS = ("morning", "midday", "evening")

_STATE = {
    "history": [],
    "seen_days": set(),
    "demand_samples": [],
    "supply_samples": [],
    "demand_response": 1.65,
    "supply_response": 1.75,
    "demand_calibration": 1.0,
    "supply_calibration": 1.0,
    "last_margin": None,
    "margins": [],
    "cell_performance": {},
    "last_submitted_round": None,
    "last_action": {},
}


def _num(value, default=0.0):
    try:
        if isinstance(value, bool):
            return default
        value = float(value)
        if math.isfinite(value):
            return value
    except (TypeError, ValueError, OverflowError):
        pass
    return default


def _integer(value, default=0):
    return int(_num(value, default))


def _clip(value, low, high):
    return max(low, min(high, value))


def _median(values, default=1.0):
    values = sorted(values)
    if not values:
        return default
    n = len(values)
    if n & 1:
        return values[n // 2]
    return 0.5 * (values[n // 2 - 1] + values[n // 2])


def _cell_map(cells):
    result = {}
    if isinstance(cells, list):
        for cell in cells:
            if isinstance(cell, dict):
                key = (cell.get("zone"), cell.get("slot"))
                result[key] = cell
    return result


def _notice_factors(zone, notice):
    """Small residual adjustments; search_index already captures most demand."""
    demand = 1.0
    supply = 1.0
    completion = 1.0
    if notice == "rail_arrivals":
        demand = 1.09 if zone == "hub" else 1.01
    elif notice == "metro_service_change":
        demand = 1.07 if zone in ("residential", "business") else 1.025
    elif notice == "roadworks":
        supply = 0.95
        completion = 0.94
    return demand, supply, completion


def _coupon_competition(rival):
    return 1.0 / (1.0 + 0.35 * max(0.0, rival) / 800.0)


def _bonus_competition(rival):
    return 1.0 / (1.0 + 0.30 * max(0.0, rival) / 700.0)


def _update_coefficients():
    # A few prior observations prevent one noisy market day from turning all
    # activities off (or making the strategy dangerously optimistic).
    d = _STATE["demand_samples"][-80:] + ([1.65] * 2 if len(_STATE["demand_samples"]) < 3 else [])
    s = _STATE["supply_samples"][-80:] + ([1.75] * 2 if len(_STATE["supply_samples"]) < 3 else [])
    _STATE["demand_response"] = _clip(_median(d), 0.0, 3.8)
    _STATE["supply_response"] = _clip(_median(s), 0.0, 3.8)


def _learn_from_receipt(receipt):
    if not isinstance(receipt, dict):
        return
    day = _integer(receipt.get("day"), -1)
    if day in _STATE["seen_days"] or not _STATE["history"]:
        return
    previous = _STATE["history"][-1]
    if previous.get("day") != day:
        return
    _STATE["seen_days"].add(day)
    cells = _cell_map(receipt.get("cells"))
    demand_ratios = {}
    supply_ratios = {}
    demand_zero = []
    supply_zero = []

    for key, base in previous["cells"].items():
        actual = cells.get(key)
        if not actual:
            continue
        offer = base["offer"]
        q0 = max(1.0, base["q"])
        s0 = max(1.0, base["s"])
        rq = _clip(_num(actual.get("requests")) / q0, 0.15, 4.5)
        rs = _clip(_num(actual.get("online")) / s0, 0.15, 4.5)
        demand_ratios[key] = rq
        supply_ratios[key] = rs
        if offer[0] <= 0 or offer[1] <= 0:
            demand_zero.append(rq)
        if offer[2] <= 0 or offer[3] <= 0:
            supply_zero.append(rs)

    if demand_zero:
        observed = _clip(_median(demand_zero), 0.65, 1.45)
        _STATE["demand_calibration"] = _clip(
            0.75 * _STATE["demand_calibration"] + 0.25 * observed, 0.72, 1.35)
    if supply_zero:
        observed = _clip(_median(supply_zero), 0.65, 1.45)
        _STATE["supply_calibration"] = _clip(
            0.75 * _STATE["supply_calibration"] + 0.25 * observed, 0.72, 1.35)

    d0 = _median(demand_zero, _STATE["demand_calibration"]) if demand_zero else _STATE["demand_calibration"]
    s0 = _median(supply_zero, _STATE["supply_calibration"]) if supply_zero else _STATE["supply_calibration"]

    for key, base in previous["cells"].items():
        actual = cells.get(key)
        if not actual:
            continue
        c, cc, b, bc = base["offer"]
        # If applications exceeded the remaining pool, the approved quota is
        # smaller than the requested one.  Receipt approval/reach fields, not
        # the original application, determine the treatment intensity.
        ca = max(0.0, _num(actual.get("coupon_approved"), cc))
        ba = max(0.0, _num(actual.get("bonus_approved"), bc))
        gc = _clip(_num(actual.get("coupon_reached"), min(cc, ca)) / max(1.0, base["q"]), 0.0, 1.0) if c > 0 else 0.0
        gb = _clip(_num(actual.get("bonus_reached"), min(bc, ba)) / max(1.0, base["s"]), 0.0, 1.0) if b > 0 else 0.0
        x = (c / (c + 500.0)) * base["coupon_comp"] * gc if c > 0 else 0.0
        y = (b / (b + 350.0)) * base["bonus_comp"] * gb if b > 0 else 0.0
        if x > 0.012 and base["q"] >= 20:
            sample = (demand_ratios.get(key, d0) - d0) / x
            _STATE["demand_samples"].append(_clip(sample, -1.0, 5.5))
        if y > 0.012 and base["s"] >= 10:
            sample = (supply_ratios.get(key, s0) - s0) / y
            _STATE["supply_samples"].append(_clip(sample, -1.0, 5.5))

        # A capacity observation is informative only when drivers were the
        # binding constraint.  In demand-limited cells matched/online is just
        # idle capacity and must not be used to lower k.
        requests = _num(actual.get("requests"))
        unmatched = _num(actual.get("unmatched"))
        online = _num(actual.get("online"))
        if requests > 20 and online > 0 and unmatched > 0.12 * requests:
            observed_k = (requests - unmatched) / online
            base["k"] = _clip(0.65 * base["k"] + 0.35 * _clip(observed_k, 0.45, 8.0), 0.50, 8.0)
        matched = max(0.0, requests - unmatched)
        if matched > 5:
            observed_conv = _num(actual.get("completed")) / matched
            base["conv"] = _clip(0.55 * base["conv"] + 0.45 * _clip(observed_conv, 0.15, 0.99), 0.18, 0.975)

        # Re-anchor the latent no-incentive level to the actual cell data.
        # Treated observations are divided by the modelled uplift; untreated
        # observations need no such assumption and receive more weight.
        if c > 0 and cc > 0:
            reached = _num(actual.get("coupon_reached"), cc)
            reach = _clip(reached / max(1.0, base["q"] * 1.03), 0.0, 1.0)
            uplift = _STATE["demand_response"] * c / (c + 500.0) * base["coupon_comp"] * reach
            inferred_q = _num(actual.get("requests")) / max(1.0, 1.0 + uplift)
            weight = 0.62
        else:
            inferred_q = _num(actual.get("requests"))
            weight = 0.78
        if inferred_q > 0:
            base["q"] = max(1.0, (1.0 - weight) * base["q"] + weight * inferred_q)
        if b > 0 and bc > 0:
            reached = _num(actual.get("bonus_reached"), bc)
            reach = _clip(reached / max(1.0, base["s"] * 1.03), 0.0, 1.0)
            uplift = _STATE["supply_response"] * b / (b + 350.0) * base["bonus_comp"] * reach
            inferred_s = online / max(1.0, 1.0 + uplift)
            weight = 0.62
        else:
            inferred_s = online
            weight = 0.78
        if inferred_s > 0:
            base["s"] = max(1.0, (1.0 - weight) * base["s"] + weight * inferred_s)

        # Hindsight counterfactual after anchoring q, s, capacity and
        # conversion.  This is much less sensitive to opening-forecast error
        # than comparing actual completions with the morning prediction.
        hindsight_base = min(base["q"], base["s"] * base["k"]) * base["conv"]
        incremental = _num(actual.get("completed")) - hindsight_base
        actual_coupon_cost = _num(actual.get("coupon_cost_fen"))
        actual_bonus_cost = _num(actual.get("bonus_cost_fen"))
        realized_margin = 700.0 * incremental - actual_coupon_cost - actual_bonus_cost
        if c > 0 and cc > 0 and b > 0 and bc > 0:
            sides = ("coupon", "bonus")
            denominator = max(1.0, actual_coupon_cost + actual_bonus_cost)
        elif c > 0 and cc > 0:
            sides = ("coupon",)
            denominator = max(1.0, actual_coupon_cost)
        elif b > 0 and bc > 0:
            sides = ("bonus",)
            denominator = max(1.0, actual_bonus_cost)
        else:
            sides = ()
            denominator = 1.0
        roi = _clip(realized_margin / denominator, -4.0, 8.0)
        for side in sides:
            perf_key = (key, side)
            old_perf = _STATE["cell_performance"].get(perf_key)
            if old_perf is None:
                perf = {"n": 1, "roi": roi, "last": roi, "day": day}
            else:
                perf = {
                    "n": old_perf["n"] + 1,
                    "roi": 0.45 * old_perf["roi"] + 0.55 * roi,
                    "last": roi,
                    "day": day,
                }
            _STATE["cell_performance"][perf_key] = perf

    previous["receipt_cells"] = cells
    total_base = sum(v["baseline_completed"] for v in previous["cells"].values())
    total_actual = _num(receipt.get("completed"))
    cost = _num(receipt.get("coupon_cost_fen")) + _num(receipt.get("bonus_cost_fen"))
    margin = 700.0 * (total_actual - total_base) - cost
    _STATE["last_margin"] = margin
    _STATE["margins"].append(margin)
    _STATE["margins"] = _STATE["margins"][-5:]
    _update_coefficients()


def _baselines(observation):
    board = observation.get("board", [])
    previous = _STATE["history"][-1] if _STATE["history"] else None
    result = {}
    for index, raw in enumerate(board):
        if not isinstance(raw, dict):
            continue
        zone = raw.get("zone")
        slot = raw.get("slot")
        if zone not in _ZONES or slot not in _SLOTS:
            continue
        key = (zone, slot)
        search = max(1.0, _num(raw.get("search_index"), 100.0))
        plans = max(0.0, _num(raw.get("driver_plans")))
        notice = raw.get("notice", "routine")
        nd, ns, nc = _notice_factors(zone, notice)
        rival_c = max(0.0, _num(raw.get("rival_coupon_fen")))
        rival_b = max(0.0, _num(raw.get("rival_bonus_fen")))

        if previous is None:
            recent_q = max(1.0, _num(raw.get("recent_requests"), 1.0))
            recent_s = max(1.0, _num(raw.get("recent_online"), 1.0))
            recent_b = max(0.0, _num(raw.get("recent_completed")))
            q = recent_q * (search / 100.0) ** 0.88 * nd
            # Intentions are current, while recent_online calibrates their
            # tendency to show up.  The blend is stable on the handover day.
            s = (0.45 * recent_s + 0.55 * max(plans, 0.35 * recent_s)) * ns
            s = max(1.0, s)
            recent_cancel = max(0.0, _num(raw.get("recent_cancelled")))
            matched = recent_b + recent_cancel
            unmatched = max(0.0, recent_q - matched)
            # completed+cancelled is exactly the number matched in the
            # handover data.  If there were unmatched requests, matched /
            # online directly identifies trips per available driver.
            k0 = matched / recent_s
            k = _clip(k0 * (1.04 if unmatched > 0.03 * recent_q else 1.15), 0.55, 8.0)
            denom = max(1.0, matched)
            conv = _clip(recent_b / denom, 0.22, 0.975) * nc
            conv = _clip(conv, 0.20, 0.975)
            baseline = min(q, s * k) * conv
        else:
            old = previous["cells"].get(key)
            if old is None:
                recent_q = max(1.0, _num(raw.get("recent_requests"), 1.0))
                recent_s = max(1.0, _num(raw.get("recent_online"), 1.0))
                q, s = recent_q, recent_s
                cb = max(0.0, _num(raw.get("recent_completed")))
                ca = max(0.0, _num(raw.get("recent_cancelled")))
                matched = cb + ca
                unmatched = max(0.0, q - matched)
                k = _clip(matched / max(1.0, s) * (1.04 if unmatched > 0.03 * q else 1.15), 0.55, 8.0)
                conv = _clip(cb / max(1.0, matched), 0.20, 0.975)
                baseline = min(q, s * k) * conv
            else:
                old_obs = old["observation"]
                old_search = max(1.0, _num(old_obs.get("search_index"), 100.0))
                old_plans = max(1.0, _num(old_obs.get("driver_plans"), 1.0))
                old_notice = old_obs.get("notice", "routine")
                ond, ons, onc = _notice_factors(zone, old_notice)
                demand_growth = (search / old_search) ** 0.88 * nd / max(0.5, ond)
                supply_growth = (max(1.0, plans) / old_plans) ** 0.82 * ns / max(0.5, ons)
                demand_growth *= math.exp(-0.00010 * (rival_c - old["rival_c"]))
                supply_growth *= math.exp(-0.00009 * (rival_b - old["rival_b"]))
                demand_growth = _clip(demand_growth, 0.55, 1.85)
                supply_growth = _clip(supply_growth, 0.60, 1.70)
                q = max(1.0, old["q"] * demand_growth)
                s = max(1.0, old["s"] * supply_growth)
                k = old["k"]
                conv = _clip(old["conv"] * nc / max(0.5, onc), 0.22, 0.97)
                baseline = min(q, s * k) * conv
                # A slow, bounded correction from untreated cells reduces
                # accumulated extrapolation error without treating an
                # incentivized yesterday as a new no-incentive baseline.
                baseline *= _STATE["demand_calibration"] ** 0.10

        baseline = _clip(baseline, 0.0, 0.98 * q)
        demand_mult = 1.0
        supply_mult = 1.0
        for side in ("coupon", "bonus"):
            perf = _STATE["cell_performance"].get((key, side))
            multiplier = 1.0
            if perf is not None:
                if perf["n"] >= 2 and perf["roi"] < -0.025:
                    multiplier = 0.0
                elif perf["last"] < -0.06 and perf["roi"] < 0.0:
                    multiplier = 0.20
            if side == "bonus":
                supply_mult = multiplier
            # Coupon economics are already identified by the global demand
            # elasticity.  A noisy one-cell counterfactual otherwise turns
            # off genuinely profitable coupons after a forecast miss.
        recent_supply_shortage = False
        recent_clear_idle_capacity = False
        capacity_may_tighten = False
        if previous is not None and previous.get("receipt_cells"):
            previous_actual = previous["receipt_cells"].get(key)
            if previous_actual:
                rr = max(0.0, _num(previous_actual.get("requests")))
                uu = max(0.0, _num(previous_actual.get("unmatched")))
                oo = max(0.0, _num(previous_actual.get("online")))
                mm = max(0.0, rr - uu)
                recent_supply_shortage = rr > 0 and uu > 0.015 * rr
                previous_offer = previous["cells"][key]["offer"]
                had_bonus = previous_offer[2] > 0 and previous_offer[3] > 0
                pickup = max(0.0, _num(previous_actual.get("mean_pickup_minutes")))
                cancelled = max(0.0, _num(previous_actual.get("cancelled")))
                pickup_cancellation_problem = pickup >= 8.0 and cancelled > 0.06 * rr
                recent_clear_idle_capacity = rr > 0 and uu <= 0 and not had_bonus and not pickup_cancellation_problem
                old_board = previous["cells"][key]["observation"]
                old_search = max(1.0, _num(old_board.get("search_index"), 100.0))
                old_plans = max(1.0, _num(old_board.get("driver_plans"), 1.0))
                capacity_may_tighten = False
        result[key] = {
            "recent_supply_shortage": recent_supply_shortage,
            "recent_clear_idle_capacity": recent_clear_idle_capacity,
            "capacity_may_tighten": capacity_may_tighten,
            "q": q,
            "s": s,
            "k": k,
            "conv": conv,
            "baseline_completed": baseline,
            "rival_c": rival_c,
            "rival_b": rival_b,
            "coupon_comp": _coupon_competition(rival_c),
            "bonus_comp": _bonus_competition(rival_b),
            "demand_mult": demand_mult,
            "supply_mult": supply_mult,
            "observation": dict(raw),
            "index": index,
        }
    return result


def _evaluate(base, coupon, bonus, coverage, demand_response, supply_response):
    """Return expected incremental margin and nominal application amount."""
    q, s = base["q"], base["s"]
    b0 = base["baseline_completed"]
    x = demand_response * coupon / (coupon + 500.0) * base["coupon_comp"] * coverage if coupon else 0.0
    y = supply_response * bonus / (bonus + 350.0) * base["bonus_comp"] * coverage if bonus else 0.0
    q1 = q * (1.0 + x)
    s1 = s * (1.0 + y)
    conv = min(0.975, base["conv"] * (1.0 + 0.055 * y))
    untreated = min(q, s * base["k"]) * base["conv"]
    treated_completed = min(q1, s1 * base["k"]) * conv
    # b0 is the independently forecast counterfactual used for scoring.
    # Recomputing an untreated value from rounded q/s/k can drift away from
    # b0; evaluating only the modelled uplift avoids that artificial margin.
    completed = b0 + (treated_completed - untreated)
    # At partial coverage, untreated users still provide their baseline
    # trips.  Only the remaining completed trips can redeem an incentive.
    treated = max(0.0, completed - b0 * (1.0 - coverage))
    margin = 700.0 * (completed - b0) - treated * (coupon + bonus)
    nominal = coverage * 1.035 * (coupon * q + bonus * s)
    return margin, nominal, completed


_COUPONS = (0, 40, 80, 140, 200, 280, 380, 520, 700, 900)
_BONUSES = (0, 60, 110, 170, 240, 330, 450, 600, 800)


def _best_offer(base, round_number):
    # Mild deterministic diversification in the first three days identifies
    # response over a wider price range.  Later days use the common estimates.
    index = base["index"]
    if round_number == 1:
        d_factor = (0.86, 1.0, 1.16)[(index + round_number) % 3]
        s_factor = (1.14, 0.88, 1.02)[(index + 2 * round_number) % 3]
    else:
        d_factor = s_factor = 1.0
    ad = _STATE["demand_response"] * d_factor * base.get("demand_mult", 1.0)
    ab = _STATE["supply_response"] * s_factor * base.get("supply_mult", 1.0)
    # A driver bonus cannot add completed trips when baseline demand is below
    # effective driver capacity.  The small conversion benefit of a bonus is
    # retained only when at least some excess requests are expected.
    if base["q"] < base["s"] * base["k"] * 0.995 and not base.get("recent_supply_shortage", False):
        ab = 0.0
    # No unmatched requests means every request was already matched.  More
    # driver notifications cannot create an incremental matched trip here;
    # do not substitute a noisy capacity forecast for this direct evidence.
    if base.get("recent_clear_idle_capacity", False) and not base.get("capacity_may_tighten", False):
        ab = 0.0
    best = (0.0, 0, 0, 0.0, base["baseline_completed"])
    for coupon in _COUPONS:
        for bonus in _BONUSES:
            margin, nominal, completed = _evaluate(base, coupon, bonus, 1.0, ad, ab)
            # Tiny deterministic tie-breaking prefers the cheaper activity.
            adjusted = margin - 0.00001 * nominal
            if adjusted > best[0]:
                best = (adjusted, coupon, bonus, nominal, completed)

    coupon, bonus = best[1], best[2]
    # Demand-limited coupon economics have a particularly simple audit:
    # 700*uplift must exceed the coupon paid on both baseline and new trips.
    # Keep a safety margin because latent demand and competitor response are
    # estimated from noisy daily counts.  A genuinely supply-limited cell can
    # still combine a coupon with a bonus, so apply this only when no bonus
    # is selected.
    if coupon and not bonus and round_number > 1:
        uplift = ad * coupon / (coupon + 500.0) * base["coupon_comp"]
        unit_margin = 700.0 * uplift - coupon * (1.0 + uplift)
        if unit_margin < 12.0:
            coupon = 0
    # On the first day retain a small amount of exploration even if a cell's
    # calibrated structural model happens to make every grid point negative.
    if round_number == 1 and coupon == 0 and bonus == 0 and index in (0, 4, 8):
        supply_limited = base["q"] > base["s"] * base["k"] * 0.92
        if supply_limited:
            bonus = (110, 170, 240)[index % 3]
        else:
            coupon = (80, 140, 200)[index % 3]
    return coupon, bonus


def _fit_budget(plans, limit):
    """Allocate reach to cells with the best incremental economics.

    Equal scaling wastes early exploration budget on low-ROI cells.  Ranking
    is deterministic and the final partly funded cell makes the allocation
    continuous rather than leaving a large unused remainder.
    """
    for p in plans:
        p["coverage"] = 0.0
    active = []
    for p in plans:
        if p["coupon"] <= 0 and p["bonus"] <= 0:
            continue
        if p["nominal"] <= 0:
            continue
        # Forced first-day probes are retained even when their prior expected
        # margin is slightly negative; otherwise negative cells are dropped.
        if p["margin"] <= 0 and not p.get("forced", False):
            continue
        roi = p["margin"] / p["nominal"]
        active.append((roi, p["margin"], p))
    active.sort(key=lambda item: (item[0], item[1]), reverse=True)
    left = max(0.0, limit)
    for _, _, p in active:
        if left <= 0:
            break
        if p["nominal"] <= left:
            p["coverage"] = 1.0
            left -= p["nominal"]
        else:
            p["coverage"] = left / p["nominal"]
            left = 0.0
    return plans


def _make_offers(plans, available, incentive_balance):
    offers = []
    hard_limit = max(0, min(_integer(available), _integer(incentive_balance)))
    for p in plans:
        base = p["base"]
        c, b = p["coupon"], p["bonus"]
        g = _clip(p.get("coverage", 1.0), 0.0, 1.0)
        cc = int(math.ceil(base["q"] * 1.035 * g)) if c > 0 and g > 0.002 else 0
        bc = int(math.ceil(base["s"] * 1.035 * g)) if b > 0 and g > 0.002 else 0
        if cc == 0:
            c = 0
        if bc == 0:
            b = 0
        if c or b:
            offers.append({
                "zone": base["observation"].get("zone"),
                "slot": base["observation"].get("slot"),
                "coupon_fen": int(c),
                "coupon_count": int(cc),
                "bonus_fen": int(b),
                "bonus_count": int(bc),
            })
            p["offer"] = (c, cc, b, bc)
        else:
            p["offer"] = (0, 0, 0, 0)

    def amount(offer):
        return offer["coupon_fen"] * offer["coupon_count"] + offer["bonus_fen"] * offer["bonus_count"]

    total = sum(amount(o) for o in offers)
    # Remove integer-ceiling overshoot without ever relying on prorating.
    # Each pass removes a large chunk, so even very large quotas are fast.
    for offer in sorted(offers, key=amount, reverse=True):
        if total <= hard_limit:
            break
        excess = total - hard_limit
        if offer["coupon_count"] and offer["coupon_fen"]:
            take = min(offer["coupon_count"], int(math.ceil(excess / offer["coupon_fen"])))
            offer["coupon_count"] -= take
            total -= take * offer["coupon_fen"]
        if total > hard_limit and offer["bonus_count"] and offer["bonus_fen"]:
            excess = total - hard_limit
            take = min(offer["bonus_count"], int(math.ceil(excess / offer["bonus_fen"])))
            offer["bonus_count"] -= take
            total -= take * offer["bonus_fen"]

    cleaned = []
    for offer in offers:
        if offer["coupon_count"] <= 0:
            offer["coupon_fen"] = 0
            offer["coupon_count"] = 0
        if offer["bonus_count"] <= 0:
            offer["bonus_fen"] = 0
            offer["bonus_count"] = 0
        if offer["coupon_fen"] or offer["bonus_fen"]:
            cleaned.append(offer)
    return cleaned[:9]


def decide(observation):
    """Return the unique action for one operating day.

    Any malformed or unfamiliar observation fails safely to a valid empty
    action rather than risking an invalid market delivery.
    """
    try:
        if not isinstance(observation, dict):
            return {}
        round_number = _integer(observation.get("round"), len(_STATE["history"]) + 1)
        round_number = max(1, min(14, round_number))
        raw_round = _integer(observation.get("round"), round_number)
        if _STATE["last_submitted_round"] == raw_round:
            # Defensive idempotence if a harness repeats an opening call.
            return _STATE["last_action"]
        _learn_from_receipt(observation.get("last_receipt"))
        available = max(0, _integer(observation.get("available_fen")))
        balance = max(0, _integer(observation.get("incentive_balance_fen")))
        if available <= 0 or balance <= 0:
            return {}
        bases = _baselines(observation)
        if not bases:
            return {}

        plans = []
        for key, base in bases.items():
            coupon, bonus = _best_offer(base, round_number)
            margin, nominal, _ = _evaluate(
                base, coupon, bonus, 1.0,
                _STATE["demand_response"] * base.get("demand_mult", 1.0),
                _STATE["supply_response"] * base.get("supply_mult", 1.0))
            plans.append({
                "base": base,
                "coupon": int(coupon),
                "bonus": int(bonus),
                "nominal": max(0.0, nominal),
                "margin": margin,
                "coverage": 1.0,
                "forced": bool(round_number == 1 and margin <= 0 and (coupon or bonus)),
                "offer": (0, 0, 0, 0),
            })

        remaining_days = max(1, 15 - round_number)
        pace = balance / float(remaining_days)
        factor = 1.30 if round_number <= 2 else 1.18
        if _STATE["last_margin"] is not None:
            if _STATE["last_margin"] > 0:
                factor *= 1.18
            else:
                factor *= 0.76
        if len(_STATE["margins"]) >= 2 and all(x < 0 for x in _STATE["margins"][-2:]):
            factor *= 0.78
        if round_number == 14:
            factor = 1.0
            pace = balance
        target = min(float(available), float(balance), max(0.0, pace * factor))
        _fit_budget(plans, target)
        if round_number == 1:
            # A coupon is paid on many baseline trips in a demand-limited
            # cell.  Probe enough users to identify elasticity, but do not
            # stake a full day of nine-cell coupon spend on an unverified
            # response assumption.  Supply bonuses are much cheaper probes.
            for p in plans:
                if p["coupon"] > 0:
                    p["coverage"] = min(p["coverage"], 0.20)
        offers = _make_offers(plans, available, balance)
        actual_offers = {(o["zone"], o["slot"]): o for o in offers}
        for p in plans:
            key = (p["base"]["observation"].get("zone"), p["base"]["observation"].get("slot"))
            o = actual_offers.get(key)
            p["offer"] = ((o["coupon_fen"], o["coupon_count"], o["bonus_fen"], o["bonus_count"]) if o else (0, 0, 0, 0))

        by_key = {(p["base"]["observation"].get("zone"), p["base"]["observation"].get("slot")): p for p in plans}
        record_cells = {}
        for key, base in bases.items():
            saved = dict(base)
            saved["offer"] = by_key[key]["offer"]
            record_cells[key] = saved
        _STATE["history"].append({"day": _integer(observation.get("round"), round_number), "cells": record_cells})
        _STATE["history"] = _STATE["history"][-16:]
        action = {"offers": offers} if offers else {}
        _STATE["last_submitted_round"] = raw_round
        _STATE["last_action"] = action
        return action
    except Exception:
        return {}
