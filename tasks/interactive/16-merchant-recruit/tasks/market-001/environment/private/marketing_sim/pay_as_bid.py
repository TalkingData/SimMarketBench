"""Price-priority allocation with each winner paying its own unit bid."""


def clear_pay_as_bid(capacity, reserve, bids):
    """Fill quantities at each buyer's own price, descending by price.

    Bids are (unit price, requested units, available funds). Earlier entries
    win ties. An unfunded or subreserve bid receives no units.
    """
    if type(capacity) is not int or capacity < 0 or type(reserve) is not int or reserve <= 0:
        raise ValueError("expected nonnegative capacity and a positive unit reserve")
    for price, quantity, funds in bids:
        if any(type(n) is not int or n < 0 for n in (price, quantity, funds)):
            raise ValueError("expected nonnegative integer prices, quantities and funds")
    results = [(0, 0)] * len(bids)
    for i in sorted(range(len(bids)), key=lambda i: -bids[i][0]):
        price, quantity, funds = bids[i]
        if price >= reserve:
            won = min(capacity, quantity, funds // price)
            results[i] = (won, won * price)
            capacity -= won
    return tuple(results)
