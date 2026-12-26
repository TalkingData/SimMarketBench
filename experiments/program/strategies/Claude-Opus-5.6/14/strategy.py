# -*- coding: utf-8 -*-
"""Listener recall strategy for the marketing workbench.

Only the Python standard library is used.  decide(observation) is called
once per week for eight weeks, and the process retains module-level state.
"""

_STATE = {
    "ready": False,
    "profiles": {},
    "global": {},
    "lift_scale": 1.0,
    "last_sent": [],
    "trial_experiment": [],
    "contact_log": {},
}


def _clip(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x


def _build_profiles(obs):
    """Rebuild each listener's complete 16-week handover timeline.

    Missing history rows are treated as zero-event weeks.  This works both
    when the handover history is dense and when it contains event rows only.
    """
    if _STATE["ready"]:
        return
    _STATE["ready"] = True

    hist_by = {}
    for row in (obs.get("history") or []):
        if not isinstance(row, (list, tuple)) or len(row) < 7:
            continue
        try:
            lid = int(row[0])
            wk = int(row[1])
            heard = int(row[2])
            msg = int(row[3])
            paid = int(row[4])
            refund = int(row[5])
            disabled = int(row[6])
        except Exception:
            continue
        if 1 <= lid <= 10000 and -15 <= wk <= 0:
            d = hist_by.setdefault(lid, {})
            d[wk] = (heard, msg, paid, refund, disabled)

    G = {
        "active_weeks": 0, "active_heard": 0,
        "expired_weeks": 0, "expired_heard": 0,
        "nat_weeks": 0, "nat_orders": 0,
        "msg1_weeks": 0, "msg1_orders": 0,
        "msg2_weeks": 0, "msg2_orders": 0,
        "orders": 0, "refunds": 0, "disabled": 0,
        "offer_orders": 0, "offer_paid_sum": 0,
    }
    profiles = {}

    for row in (obs.get("listeners") or []):
        if not isinstance(row, (list, tuple)) or len(row) < 7:
            continue
        try:
            lid = int(row[0])
        except Exception:
            continue
        if not (1 <= lid <= 10000):
            continue

        p = {
            "active_weeks": 0, "active_heard": 0,
            "expired_weeks": 0, "expired_heard": 0,
            "nat_weeks": 0, "nat_orders": 0,
            "msg1_weeks": 0, "msg1_orders": 0,
            "msg2_weeks": 0, "msg2_orders": 0,
            "orders": 0, "refunds": 0, "disabled": 0,
            "paid_sum": 0,
        }
        valid_to = -99
        h = hist_by.get(lid) or {}
        for w in range(-15, 1):
            r = h.get(w)
            if r is None:
                heard = msg = paid = refund = disabled = 0
            else:
                heard, msg, paid, refund, disabled = r

            was_active = valid_to >= w
            if was_active:
                p["active_weeks"] += 1
                G["active_weeks"] += 1
            else:
                p["expired_weeks"] += 1
                G["expired_weeks"] += 1

            if heard > 0:
                if was_active:
                    p["active_heard"] += 1
                    G["active_heard"] += 1
                else:
                    p["expired_heard"] += 1
                    G["expired_heard"] += 1

            if not was_active and msg == 0:
                p["nat_weeks"] += 1
                G["nat_weeks"] += 1

            if not was_active:
                if msg == 1:
                    p["msg1_weeks"] += 1
                    G["msg1_weeks"] += 1
                elif msg == 2:
                    p["msg2_weeks"] += 1
                    G["msg2_weeks"] += 1

            if paid > 0:
                p["orders"] += 1
                G["orders"] += 1
                p["paid_sum"] += paid
                if msg == 2:
                    G["offer_orders"] += 1
                    G["offer_paid_sum"] += paid
                if not was_active:
                    if msg == 1:
                        p["msg1_orders"] += 1
                        G["msg1_orders"] += 1
                    elif msg == 2:
                        p["msg2_orders"] += 1
                        G["msg2_orders"] += 1
                    else:
                        p["nat_orders"] += 1
                        G["nat_orders"] += 1
                if refund:
                    p["refunds"] += 1
                    G["refunds"] += 1
                else:
                    nv = w + 3
                    if nv > valid_to:
                        valid_to = nv

            if disabled:
                p["disabled"] += 1
                G["disabled"] += 1

        profiles[lid] = p

    # Global rates, shrunk with conservative pseudo-counts.
    engage_global = (
        (G["active_heard"] + 0.5 * G["expired_heard"]) /
        max(1.0, G["active_weeks"] + 0.5 * G["expired_weeks"])
    )
    p_nat_global = (G["nat_orders"] + 1.0) / (G["nat_weeks"] + 20.0)
    p_msg1_global = (G["msg1_orders"] + 1.5) / (G["msg1_weeks"] + 20.0)
    p_msg2_global = (G["msg2_orders"] + 2.0) / (G["msg2_weeks"] + 20.0)
    lift1 = _clip(p_msg1_global - p_nat_global, 0.005, 0.35)
    lift2 = _clip(p_msg2_global - p_nat_global, 0.0, 0.40)

    if G["msg2_weeks"] >= 30:
        if G["offer_orders"] > 0:
            avg_offer_disc = (29.0 * G["offer_orders"] - G["offer_paid_sum"]) / G["offer_orders"]
        else:
            avg_offer_disc = 5.0
        avg_offer_disc = _clip(avg_offer_disc, 1.0, 28.0)
        disc_elasticity = (p_msg2_global - p_msg1_global) / avg_offer_disc
        if disc_elasticity <= 0:
            disc_elasticity = 0.003
        disc_elasticity = _clip(disc_elasticity, 0.0005, 0.020)
    else:
        disc_elasticity = 0.003

    refund_global = (G["refunds"] + 1.0) / (G["orders"] + 20.0)
    active_listen_rate = G["active_heard"] / max(1.0, G["active_weeks"])
    active_listen_rate = _clip(active_listen_rate, 0.45, 1.0)
    royalty_per_order = 4.0 * 0.45 * active_listen_rate

    G["engage_global"] = engage_global
    G["p_nat_global"] = p_nat_global
    G["p_msg1_global"] = p_msg1_global
    G["p_msg2_global"] = p_msg2_global
    G["lift1"] = lift1
    G["lift2"] = lift2
    G["disc_elasticity"] = disc_elasticity
    G["refund_global"] = refund_global
    G["royalty_per_order"] = royalty_per_order

    _STATE["profiles"] = profiles
    _STATE["global"] = G


def _listener_features(lid):
    p = _STATE["profiles"].get(lid)
    G = _STATE["global"]
    if p is None:
        return (0.2 * G["engage_global"], 0.2 * G["p_nat_global"], 0.2 * G["lift1"], 1.0, G["refund_global"])

    engage = (
        (p["active_heard"] + 0.5 * p["expired_heard"] + 2.0 * G["engage_global"]) /
        (p["active_weeks"] + 0.5 * p["expired_weeks"] + 2.0)
    )
    p_nat = (p["nat_orders"] + 3.0 * G["p_nat_global"]) / (p["nat_weeks"] + 3.0)

    mw = p["msg1_weeks"] + p["msg2_weeks"]
    mo = p["msg1_orders"] + p["msg2_orders"]
    p_msg = (mo + 4.0 * (p_nat + G["lift1"])) / (mw + 4.0)
    lift = _clip(p_msg - p_nat, 0.005, 0.40)

    if p["orders"] > 0:
        avg_paid = p["paid_sum"] / float(p["orders"])
        disc_usage = _clip((29.0 - avg_paid) / 29.0, 0.0, 1.0)
        sens = 0.8 + 0.9 * disc_usage
    elif mw > 0:
        sens = 1.2
    else:
        sens = 1.0

    refund = (p["refunds"] + 8.0 * G["refund_global"]) / (p["orders"] + 8.0)
    return (engage, p_nat, lift, sens, refund)


def _update_feedback(obs, round_no):
    """Update individual responsiveness from last week's realised events."""
    events = obs.get("events") or []
    for row in events:
        if not isinstance(row, (list, tuple)) or len(row) < 10:
            continue
        try:
            lid = int(row[0])
            sent = int(row[1])
            heard = int(row[5])
            paid = int(row[7])
        except Exception:
            continue
        if not (1 <= lid <= 10000):
            continue
        log = _STATE["contact_log"].setdefault(lid, {"count": 0, "last_round": -99, "heard": 0, "paid": 0, "failed": 0})
        if sent:
            log["count"] += 1
            log["last_round"] = round_no - 1
            if heard:
                log["heard"] += 1
            if paid:
                log["paid"] += 1
            if not heard and not paid:
                log["failed"] += 1
        # Store a small individual adjustment multiplier used in scoring.
        if sent and not heard:
            log["stale"] = True
        if sent and (heard or paid):
            log["stale"] = False


def _contact_allowed(lid, round_no):
    """Limit repeated contacts: one contact per campaign for non-responders."""
    log = _STATE["contact_log"].get(lid)
    if not log:
        return True
    # A recent contact should never be repeated immediately; the API may allow
    # it, but repeated messages to the same silent listener are wasteful.
    if round_no - log.get("last_round", -99) <= 2:
        return False
    # If the listener never responded to a previous contact, stop after one
    # attempt.  A listener who did respond may be worth one later reminder.
    if log.get("failed", 0) >= 1 and log.get("heard", 0) == 0 and log.get("paid", 0) == 0:
        return False
    if log.get("count", 0) >= 2:
        return False
    return True


def _score_listener(lid, work, recent, progress, valid_to, authorized, eligible,
                    round_no, latest, update, rival):
    if not authorized or not eligible:
        return None
    if valid_to >= round_no:
        # Current subscribers cannot add a new subscription this week in the
        # contract's model.  Contacting them would mainly create royalty cost.
        return None
    # Defensive contract check: the workbench should already enforce this,
    # but never message a listener whose last effective listening was within
    # the last two weeks.
    if recent >= 0 and round_no - recent < 2:
        return None
    if not _contact_allowed(lid, round_no):
        return None

    engage, p_nat, lift, sens, refund = _listener_features(lid)
    G = _STATE["global"]

    silence = round_no - recent if recent >= -15 else 99
    if silence <= 3:
        rec = 1.25
    elif silence <= 6:
        rec = 1.05
    elif silence <= 10:
        rec = 0.85
    else:
        rec = 0.65

    gap = latest[work] - progress
    if gap <= 1:
        gapf = 1.10
    elif gap <= 5:
        gapf = 1.00
    elif gap <= 12:
        gapf = 0.85
    else:
        gapf = 0.70

    if update:
        upd = 1.15
    elif rival:
        upd = 0.95
    else:
        upd = 1.00
    if rival and update:
        upd *= 1.03

    p_nat_week = _clip(p_nat * rec * gapf * upd, 0.001, 0.35)
    lift_week = lift * rec * gapf * upd * _STATE.get("lift_scale", 1.0)
    p_msg_week = _clip(p_nat_week + lift_week, 0.0, 0.85)

    # Message theme: release when there is a fresh episode and the listener is
    # near the current front; otherwise a continue/resume reminder.
    if update and gap <= 4:
        message = "release"
    else:
        message = "continue"

    royalty = G["royalty_per_order"]
    refund_adj = _clip(1.0 - refund, 0.25, 1.0)
    margin0 = 29.0 * 0.96 - royalty
    profit0 = (p_msg_week - p_nat_week) * margin0 * refund_adj - 0.38

    best_d = 0
    best_profit = profit0
    best_p = p_msg_week

    elasticity = G["disc_elasticity"] * sens
    for d in (1, 2, 3):
        extra = d * elasticity * (1.0 - p_msg_week)
        if extra > 0.25:
            extra = 0.25
        pd = _clip(p_msg_week + extra, 0.0, 0.90)
        margin_d = (29.0 - d) * 0.96 - royalty
        profit_d = (pd - p_nat_week) * margin_d * refund_adj - 0.38
        if profit_d > best_profit + 0.01:
            best_profit = profit_d
            best_d = d
            best_p = pd

    # A tiny positive expected profit is enough to justify the 0.38 send fee.
    if best_profit <= 0.015:
        return None
    return (best_profit, best_p, best_d, message)


def decide(observation):
    if not isinstance(observation, dict):
        return {"batches": []}

    _build_profiles(observation)

    try:
        round_no = int(observation.get("round", 1))
    except Exception:
        round_no = 1
    round_no = max(1, min(8, round_no))
    _update_feedback(observation, round_no)

    updates = observation.get("updates") or [False, False]
    rivals = observation.get("rival_releases") or [False, False]
    latest = observation.get("latest") or [1, 1]

    candidates = {0: [], 1: []}
    for row in (observation.get("listeners") or []):
        if not isinstance(row, (list, tuple)) or len(row) < 7:
            continue
        try:
            lid = int(row[0])
            work = int(row[1])
            recent = int(row[2])
            progress = int(row[3])
            valid_to = int(row[4])
            authorized = int(row[5])
            eligible = int(row[6])
        except Exception:
            continue
        if work not in (0, 1) or not (1 <= lid <= 10000):
            continue
        q = _score_listener(
            lid, work, recent, progress, valid_to, authorized, eligible,
            round_no, latest, bool(updates[work]), bool(rivals[work])
        )
        if q is None:
            continue
        profit, p_msg, discount, message = q
        candidates[work].append((profit, p_msg, lid, discount, message))

    # The expected-profit filter is the main control.  The cap is only a
    # guard against a badly over-optimistic model in a single week.
    caps = {0: 1700, 1: 1700}
    if round_no == 1:
        caps = {0: 1100, 1: 1100}
    elif round_no == 8:
        caps = {0: 1400, 1: 1400}

    used = set()
    batches = []
    for work in (0, 1):
        arr = candidates[work]
        arr.sort(reverse=True)
        arr = arr[:caps[work]]
        groups = {}
        disc_used = 0
        for profit, p_msg, lid, discount, message in arr:
            if lid in used:
                continue
            used.add(lid)
            if discount and disc_used >= 150:
                discount = 0
            if discount:
                disc_used += 1
            key = (message, int(discount))
            groups.setdefault(key, []).append(lid)
        for (message, discount), ids in groups.items():
            if not ids:
                continue
            batch = {"ids": ids}
            if message != "continue":
                batch["message"] = message
            if discount:
                batch["discount_yuan"] = discount
            batches.append(batch)

    # Remember this week's contacts for repetition control.
    for b in batches:
        for lid in b.get("ids", []):
            log = _STATE["contact_log"].setdefault(lid, {"count": 0, "last_round": -99, "heard": 0, "paid": 0, "failed": 0})
            # Actual send count will be corrected from next week's events;
            # mark the round now to prevent immediate repetition.
            if log.get("last_round", -99) != round_no:
                log["last_round"] = round_no

    return {"batches": batches}
