"""Clear individually scored placements against the bidders' remaining budgets."""
import numpy as np


def clear_scored_placements(prices, scores, floors, budgets):
    """Sell each row in arrival order to its highest-scoring funded bidder.

    Columns are bidders in tie-break order. A nonpositive score sits out.
    Winners pay their own offered price. Return winner indices (-1 for an
    unsold row) and the total charge for each bidder, in integer minor units.
    """
    prices, scores, floors = map(np.asarray, (prices, scores, floors))
    if (prices.ndim != 2 or not prices.shape[1] or scores.shape != prices.shape
            or len(budgets) != prices.shape[1] or floors.shape != (len(prices),)):
        raise ValueError("expected matching opportunity rows and bidder columns")
    if (prices.dtype.kind not in "iu" or np.any(prices < 0)
            or floors.dtype.kind not in "iu" or np.any(floors < 0)
            or any(type(limit) is not int or limit < 0 for limit in budgets)):
        raise ValueError("expected nonnegative integer prices, floors and budgets")
    if scores.dtype.kind not in "iuf" or not np.all(np.isfinite(scores)):
        raise ValueError("expected finite numeric placement scores")

    remaining = list(budgets)
    eligible = (scores > 0) & (prices >= floors[:, None])
    winners = np.full(len(prices), -1, dtype=int)
    for row in range(len(prices)):
        winner = -1
        for bidder in range(len(budgets)):
            if (eligible[row, bidder] and int(prices[row, bidder]) <= remaining[bidder]
                    and (winner < 0 or scores[row, bidder] > scores[row, winner])):
                winner = bidder
        if winner >= 0:
            winners[row] = winner
            remaining[winner] -= int(prices[row, winner])
    return winners, tuple(limit - balance for limit, balance in zip(budgets, remaining))
