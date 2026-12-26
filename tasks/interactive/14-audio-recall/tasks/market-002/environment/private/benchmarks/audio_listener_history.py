"""Vectorized longitudinal handover generator. All monetary inputs are synthetic."""

import argparse
import base64
import json
import zlib

import numpy as np
from marketing_sim import sampling

N = 10_000
WEEKS = 16


def pack(rows):
    return base64.b64encode(zlib.compress(rows.astype("<i2").tobytes(), 1)).decode(
        "ascii"
    )


def unpack(data, width):
    return np.frombuffer(zlib.decompress(base64.b64decode(data)), dtype="<i2").reshape(
        -1, width
    )


def generate(seed):
    """Warm up a larger pool then sample a dormant cohort; IDs have no sorting semantics."""
    rng = sampling.stream(seed, "listener-handover-v2")
    n = 32_000
    series = rng.integers(2, size=n)
    taste, time, thrift, response = rng.normal(size=(4, n))
    affinity = 1 / (1 + np.exp(-(0.85 * taste + 0.65 * response)))
    price_sensitivity = 1 / (1 + np.exp(-(0.85 * thrift - 0.3 * taste)))
    availability = time.copy()
    latest = np.array([8, 8])
    episode = rng.integers(1, 8, n)
    until = np.full(n, -99)
    consent = rng.random(n) > 0.03
    visits = np.zeros(n, int)
    frequency = np.zeros(n, int)
    last = np.full(n, -99)
    last_contact = np.full(n, -99)
    last_paid = np.full(n, 29)
    calendars, logs = [], []
    for w in range(1 - WEEKS, 1):
        update = rng.random(2) < [0.57, 0.44]
        peer = rng.random(2) < (0.22 + 0.25 * update)
        latest += update
        calendars.append([w, *latest.tolist(), *peer.astype(int).tolist()])
        availability = 0.66 * availability + 0.20 * time + rng.normal(0, 0.75, n)
        # A campaign addresses eligible people, may be ignored, and can exhaust permission.
        send = (
            consent & (w - last >= 2) & (rng.random(n) < 0.052 + 0.055 * update[series])
        )
        discount = send & (rng.random(n) < 0.40)
        frequency += send
        last_contact[send] = w
        loss = send & (rng.random(n) < 0.035 + 0.02 * frequency)
        consent[loss] = False
        at_edge = episode >= latest[series] - update[series]
        logits = (
            -1.40
            + 0.55 * taste
            + 0.80 * availability
            + 0.67 * (last == w - 1)
            + 0.83 * (update[series] & at_edge)
            - 0.65 * peer[series]
            + send * (0.65 * affinity - 0.08 * frequency)
        )
        play = rng.random(n) < 1 / (1 + np.exp(-logits))
        advance = 1 + (rng.random(n) < affinity) + rng.integers(0, 2, n)
        episode[play] = np.minimum(latest[series[play]], episode[play] + advance[play])
        visits += play
        last[play] = w
        buy = (
            play
            & (until < w)
            & (
                rng.random(n)
                < 0.14 + 0.36 * affinity + discount * 0.23 * price_sensitivity
            )
        )
        price = np.where(discount, 19, 29)
        refund = buy & (rng.random(n) < 0.03 + 0.075 * price_sensitivity)
        kept = buy & ~refund
        last_paid[kept] = price[kept]
        until[kept] = w + 3
        active = play | send
        logs.append(
            np.column_stack(
                [
                    np.flatnonzero(active),
                    np.full(active.sum(), w),
                    np.where(play, episode, 0)[active],
                    np.where(send, np.where(discount, 2, 1), 0)[active],
                    np.where(buy, price, 0)[active],
                    refund[active],
                    loss[active],
                ]
            )
        )
    pool = np.flatnonzero((visits >= 2) & (last <= -1))
    if len(pool) < N:
        raise RuntimeError("insufficient eligible handover population")
    keep = rng.choice(pool, N, replace=False)
    remap = np.zeros(n, int)
    remap[keep] = np.arange(1, N + 1)
    logs = np.concatenate(logs)
    events = logs[remap[logs[:, 0]] > 0].copy()
    events[:, 0] = remap[events[:, 0]]
    # Public opening state and private continuous propensities derive from the same history.
    rows = np.column_stack(
        [
            series,
            last,
            episode,
            until,
            consent,
            frequency,
            last_contact,
            last_paid,
            visits,
            np.rint(1000 * affinity),
            np.rint(1000 * price_sensitivity),
            np.rint(100 * availability),
        ]
    )[keep]
    return dict(rows=pack(rows), events=pack(events), calendar=calendars)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Write the handover's public records as JSON."
    )
    parser.add_argument("--seed", type=int, required=True)
    args = parser.parse_args()
    data = generate(args.seed)
    rows = unpack(data["rows"], 12)
    print(
        json.dumps(
            dict(
                past_calendar=data["calendar"],
                history=unpack(data["events"], 7).tolist(),
                listeners=[
                    [i, *r[:5].tolist(), int(r[4] and 1 - r[1] >= 2)]
                    for i, r in enumerate(rows, 1)
                ],
            ),
            separators=(",", ":"),
        )
    )
