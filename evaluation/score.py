"""SimMarketBench v0.5. One mode per call. Use official_score for ranking."""
from math import fsum

# Opening balances in yuan, keyed by the exact published task directory.
OPENING_YUAN = {
    "washcare_auto_scale_v60": 3_000_000,
    "cleaning_lead_acquisition_v41": 100_000,
    "sport_earphones_v30": 360_000,
    "nanchuang_api_v46": 30_000_000,
    "nut_gifting_v40": 190_000,
    "commute_shoes_v41": 280_000,
    "commute_backpack_v40": 420_000,
    "rental_cleaning_v20": 220_000,
    "restaurant_saas_v30": 260_000,
    "outdoor_store_v30": 520_000,
    "apparel_live_v3": 136_983,  # rack at unit cost
    "dining_v3": 59_000,
    "note_activation_v3": 175_000,
    "audio_recall_v3": 20_300,  # one message and trial per listed listener
    "team_invites_v4": 147_000,
    "merchant_recruit_v4": 1_910_000,
    "ride_incentives_v3": 300_000,
    "county_partners_v3": 2_000_000,
    "convention_hotel_v101": 2_500_000,
    "phone_buyback_v1": 5_740_000,
}


def market_score(task, gain_fen):
    capital = 100 * OPENING_YUAN[task]
    if gain_fen == "model_failure":
        return -100
    if type(gain_fen) is not int:
        raise ValueError("expected integer fen or confirmed model_failure")
    return 100 * gain_fen / (abs(gain_fen) + capital)


def _task_score(task, batches):
    means = [fsum(market_score(task, v) for v in b) / len(b) for b in batches]
    return fsum(means) / len(means)


def score(results):
    """Research only. Anonymous batches cannot establish ranking eligibility."""
    if results.keys() != OPENING_YUAN.keys():
        raise ValueError("expected all 20 task versions")
    scores = []
    for task, batches in results.items():
        if not batches or not batches[0] or any(len(b) != len(batches[0]) for b in batches):
            raise ValueError(f"{task}: incomplete batch")
        scores.append(_task_score(task, batches))
    return fsum(scores) / len(scores)


def official_score(plan, results, *, protocol_ok):
    """Return the rankable score or raise ValueError. Use one frozen plan per mode.

    plan[task][group] lists the scheduled IDs. For A, group by submission
    then market. For B, group by market then session. Results use the same
    keys, with integer fen or adjudicated status strings at the leaves.
    """
    if protocol_ok is not True:
        raise ValueError("protocol compliance required for ranking")
    if plan.keys() != OPENING_YUAN.keys() or results.keys() != plan.keys():
        raise ValueError("expected all 20 registered task versions")
    scores = []
    for task, groups in plan.items():
        actual = results[task]
        if not groups or actual.keys() != groups.keys():
            raise ValueError(f"{task}: group coverage mismatch")
        batches = []
        for group, ids in groups.items():
            records = actual[group]
            if not ids or len(set(ids)) != len(ids) or records.keys() != set(ids):
                raise ValueError(f"{task}/{group}: scheduled IDs mismatch")
            for key, value in records.items():
                if type(value) is not int and value != "model_failure":
                    raise ValueError(f"{task}/{group}/{key}: unresolved result {value!r}")
            batches.append(records.values())
        scores.append(_task_score(task, batches))
    return fsum(scores) / len(scores)
