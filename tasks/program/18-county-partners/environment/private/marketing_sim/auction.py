"""Allocate a finite pool at a common clearing price."""
from collections.abc import Sequence


def clear_bid_pool(
    capacity: int, price: int, bids: Sequence[tuple[int, int]], *, units_per_lot: int = 1,
    quantity_limits: Sequence[int] | None = None,
) -> tuple[tuple[int, int], ...]:
    """Return (units, charge) for each (maximum lot price, budget), in bid order.

    Eligible bids share supply in proportion to their price limits. Any remainder
    goes to the highest remaining bidders, with input order breaking ties.
    Charges are rounded up once per bidder in integer money units.
    """
    if type(capacity) is not int or capacity < 0:
        raise ValueError("capacity must be a nonnegative integer")
    if type(price) is not int or price <= 0 or type(units_per_lot) is not int or units_per_lot <= 0:
        raise ValueError("lot price and units per lot must be positive integers")
    if quantity_limits is None:
        quantity_limits = [capacity] * len(bids)
    if len(quantity_limits) != len(bids):
        raise ValueError("each bid requires a quantity limit")

    eligible = []
    total_weight = 0
    for index, (limit, budget) in enumerate(bids):
        if type(limit) is not int or limit < 0 or type(budget) is not int or budget < 0:
            raise ValueError("price limits and budgets must be nonnegative integers")
        quantity = quantity_limits[index]
        if type(quantity) is not int or quantity < 0:
            raise ValueError("quantity limits must be nonnegative integers")
        if budget and quantity and limit >= price:
            wanted = min(capacity, quantity, budget * units_per_lot // price)
            eligible.append((index, limit, wanted))
            total_weight += limit

    units = [0] * len(bids)
    for index, limit, wanted in eligible:
        units[index] = min(wanted, capacity * limit // total_weight)
    remaining = capacity - sum(units)
    for index, _, wanted in sorted(eligible, key=lambda bid: -bid[1]):
        extra = min(remaining, wanted - units[index])
        units[index] += extra
        remaining -= extra

    return tuple((count, (count * price + units_per_lot - 1) // units_per_lot) for count in units)
