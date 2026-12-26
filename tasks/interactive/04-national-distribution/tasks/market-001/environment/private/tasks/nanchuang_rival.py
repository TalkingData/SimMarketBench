"""A cash-constrained rival using only its own published view.

All prices are fen. The returned promotion is a one-week commitment for the
following week. The session owns publication, authorization and settlement.
Thresholds below are scenario policy assumptions, not estimates from real firms.
"""
from copy import deepcopy


REGULAR_PRICE_FEN = 29_900
MIN_PRICE_FEN = 23_900


def decide(view, memory=None, *, reactive=True):
    """Return (action, next_memory) without mutating the view or prior memory.

    stocks and receipt quantities use the same stock keys. public_prices maps
    province to Nanchuang's already effective retail price. Commit next_memory
    only after the whole market week succeeds.
    """
    state = deepcopy(memory) if memory is not None else {
        "initial_cash_fen": view["cash_fen"],
        "targets": {key: row["free_units"] + row["in_transit_units"]
                    for key, row in view["stocks"].items()},
        "sales": {key: [] for key in view["stocks"]},
        "last_receipt_week": 0,
        "previous_free": {},
    }
    receipt = view.get("last_receipt") or {}
    receipt_week = receipt.get("week", 0)
    if receipt_week > state["last_receipt_week"]:
        for key in view["stocks"]:
            sold = receipt.get("sold_units", {}).get(key, 0)
            refunded = receipt.get("refunded_units", {}).get(key, 0)
            estimate = max(0, sold - refunded)
            previous_free = state["previous_free"].get(key, 0)
            # A near-empty shelf censors observed demand. The correction uses
            # only last week's own opening stock and delivered sales.
            if previous_free > 0 and sold * 100 >= previous_free * 85:
                estimate = estimate * 5 // 4
            history = state["sales"][key]
            history.append(estimate)
            state["sales"][key] = history[-4:]
        state["last_receipt_week"] = receipt_week

    cash = view["cash_fen"]
    reserve = state["initial_cash_fen"] // 20
    budget = max(0, cash - reserve)
    scarce_cash = cash * 5 < state["initial_cash_fen"]
    remaining = max(0, view["weeks"] - view["week"])
    cover = min(3, remaining)
    requests, promotion = [], {}
    for key, stock in sorted(view["stocks"].items()):
        history = state["sales"][key]
        initial_target = state["targets"][key]
        recent = (sum(history[-2:]) // len(history[-2:]) if history
                  else max(1, initial_target // 3))
        prior = sum(history[:-2]) // len(history[:-2]) if len(history) > 2 else recent
        have = stock["free_units"] + stock["in_transit_units"]
        target = initial_target * cover // 3
        if reactive:
            target = recent * cover
            # Signed future slots need inventory before their first day.
            province = key.rsplit("/", 1)[0]
            target += view.get("reservations", {}).get(province, 0)
            if scarce_cash:
                target = target // 2
        gap = min(max(0, target - have), stock["max_buy_units"])
        # Scarce procurement cash goes first to the least stocked sales pools.
        shortage = gap / max(1, target)
        requests.append((shortage, recent, key, gap, stock["unit_price_fen"]))

        if reactive and remaining and stock["free_units"]:
            province = key.rsplit("/", 1)[0]
            public_price = view.get("public_prices", {}).get(province, REGULAR_PRICE_FEN)
            falling = len(history) > 2 and recent * 5 < prior * 4
            enough = have > max(1, recent * 3 // 2)
            excess = have > max(initial_target // 4, recent * 4)
            price = REGULAR_PRICE_FEN
            if excess or (falling and enough):
                price = 26_900
            if enough and public_price < REGULAR_PRICE_FEN:
                price = min(price, public_price)
            if scarce_cash and enough:
                price = min(price, 24_900)
            if remaining < 3 and have > max(1, recent * remaining):
                price = MIN_PRICE_FEN
            # A margin floor covers ordinary retail fees as well as acquisition.
            price = max(MIN_PRICE_FEN, stock["unit_price_fen"] + 5_000, price)
            if price < REGULAR_PRICE_FEN:
                promotion[province] = price

    buy = {}
    # Fixed inventory policy uses a stable province order even under scarcity.
    requests.sort(key=lambda row: (-row[0], -row[1], row[2]) if reactive else row[2])
    for _, _, key, gap, unit_price in requests:
        units = min(gap, budget // unit_price)
        if units:
            buy[key] = units
            budget -= units * unit_price
    state["previous_free"] = {key: stock["free_units"] for key, stock in view["stocks"].items()}
    return {"buy": buy, "promotion": promotion}, state
