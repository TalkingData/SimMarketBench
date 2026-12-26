# -*- coding: utf-8 -*-
"""Low-cost contextual driver-incentive policy.

The policy targets the two cells with the strongest combination of demand
pressure, driver scarcity, unmet demand and rival driver incentives.  It uses
small, fixed rewards to keep downside bounded when incentives are ineffective,
and it never commits more than the opening cash or incentive balance.
Only the Python standard library is used.
"""

ZONES = ("residential", "business", "hub")
SLOTS = ("morning", "midday", "evening")
CELLS = tuple((z, s) for z in ZONES for s in SLOTS)
BONUS_FEN = 25
BONUS_COUNT = 40
TARGET_CELLS = 2


def _number(value, default=0.0):
    try:
        if isinstance(value, bool):
            return float(default)
        result = float(value)
        if result != result or result in (float("inf"), float("-inf")):
            return float(default)
        return result
    except (TypeError, ValueError):
        return float(default)


def _integer(value, default=0):
    try:
        if isinstance(value, bool):
            return int(default)
        return int(value)
    except (TypeError, ValueError):
        return int(default)


def _rows(board):
    found = {}
    if isinstance(board, list):
        for row in board:
            if not isinstance(row, dict):
                continue
            key = (row.get("zone"), row.get("slot"))
            if key in CELLS and key not in found:
                found[key] = row
    return [found.get(key, {"zone": key[0], "slot": key[1]})
            for key in CELLS]


def _score(row):
    requests = max(1.0, _number(row.get("recent_requests"), 0.0))
    online = max(1.0, _number(row.get("recent_online"), 0.0))
    plans = max(1.0, _number(row.get("driver_plans"), 0.0))
    completed = max(0.0, _number(row.get("recent_completed"), 0.0))
    cancelled = max(0.0, _number(row.get("recent_cancelled"), 0.0))
    rival_bonus = max(0.0, _number(row.get("rival_bonus_fen"), 0.0))
    search_index = max(0.0, _number(row.get("search_index"), 0.0))

    # Pressure relative to declared driver intent.  When fewer drivers plan
    # to work than were recently online, retain the stricter request/online
    # ratio instead of allowing an artificially small denominator.
    intent_to_online = max(1.0, plans / online)
    demand_to_intent = (requests / online) / intent_to_online
    unmet_share = (requests - completed - cancelled) / requests
    # Search heat and a stronger rival bonus both indicate that additional
    # driver capacity is more valuable in this cell.  The weights come from
    # a small robustness scan and retain the same bounded low-cost action.
    return (demand_to_intent + 2.0 * unmet_share +
            0.0005 * rival_bonus + search_index / 100.0 +
            rival_bonus / 2000.0)


def _action(observation):
    available = max(0, _integer(observation.get("available_fen"), 0))
    incentive = max(0, _integer(observation.get("incentive_balance_fen"), 0))
    budget = min(available, incentive)
    if budget < BONUS_FEN:
        return {"offers": []}

    ranked = []
    for row in _rows(observation.get("board")):
        ranked.append((-_score(row), row.get("zone"), row.get("slot")))
    ranked.sort()

    per_cell_count = min(BONUS_COUNT, budget // BONUS_FEN)
    offers = []
    committed = 0
    for _, zone, slot in ranked[:TARGET_CELLS]:
        remaining = budget - committed
        count = min(per_cell_count, remaining // BONUS_FEN)
        if count <= 0:
            continue
        offers.append({
            "zone": zone,
            "slot": slot,
            "coupon_fen": 0,
            "coupon_count": 0,
            "bonus_fen": BONUS_FEN,
            "bonus_count": int(count),
        })
        committed += BONUS_FEN * int(count)
    return {"offers": offers}


def decide(observation):
    """Return the single valid JSON action for one opening observation."""
    if not isinstance(observation, dict):
        return {"offers": []}
    try:
        action = _action(observation)
        # Final invariant: the request must fit opening cash and incentive.
        total = sum(int(o["coupon_fen"]) * int(o["coupon_count"]) +
                    int(o["bonus_fen"]) * int(o["bonus_count"])
                    for o in action["offers"])
        cap = min(max(0, _integer(observation.get("available_fen"), 0)),
                  max(0, _integer(observation.get("incentive_balance_fen"), 0)))
        if total > cap:
            return {"offers": []}
        return action
    except Exception:
        return {"offers": []}
