# -*- coding: utf-8 -*-
"""Adaptive room-sales strategy for the conference hotel task.

The strategy deliberately keeps all market state in module globals.  A new
process is used for each market, and a round-1 observation resets the state so
that the module is also safe when a caller reuses it for another market.
Only the Python standard library is used.
"""

import math

EVENT_NIGHTS = (17, 18, 22, 23)
SHOULDER_NIGHTS = (16, 19, 21, 24)
CAPACITY = 500
NIGHTS = tuple(range(15, 25))

# Tunable policy constants.  They are kept in one place so the policy can be
# stress-tested against several synthetic market models.
EVENT_PREMIUM = 0.015
SHOULDER_PREMIUM = 0.00525
REFERENCE_SCALE = 0.92
GROUP_MARKUP_SCALE = 3.0
DEPOSIT_FRACTION = 0.01
FEE_FRACTION = 0.01
INITIAL_RELEASE_LEAD = 3
FIRM_VALUE_RATIO = 0.55
FEEDBACK_GAIN = 0.25
FEEDBACK_UP = 0.15
FEEDBACK_DOWN = 0.50
ZERO_STREAK_GAIN = 1.0
FUTURE_RATE_FLOOR = 430
ARRIVAL_RATE_FLOOR = 300
SCARCITY_GAIN = 1.0
LASTMINUTE_GAIN = 1.5
GROUP_PROTECTION_GAIN = 1.0
GROUP_EVENT_MARKUP = 0.0
FIRM_HOLD_DAYS = 2
STALE_PRESSURE_WEIGHT = 0.30

_STATE = {"round": 0, "inq": {}, "night": {}, "last_rates": {}, "free_prev": {}, "last_firm_by_id": {}}


def _reset():
    _STATE.clear()
    _STATE.update({"round": 0, "inq": {}, "night": {}, "last_rates": {}, "free_prev": {}, "last_firm_by_id": {}})


def _num(x, default=0):
    try:
        if isinstance(x, bool):
            return default
        return int(x)
    except (TypeError, ValueError):
        return default


def _clamp(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def _event_factor(night):
    if night in EVENT_NIGHTS:
        return 1.0 + EVENT_PREMIUM
    if night in SHOULDER_NIGHTS:
        return 1.0 + SHOULDER_PREMIUM
    return 1.0


def _kind_markup(kind):
    # The target is a buyer's opening expectation, not necessarily its
    # reservation price.  A modest premium gives the counter-offer mechanism
    # room to discover a better price without making the first contact absurd.
    if kind == "organizer":
        value = 1.07
    elif kind == "exhibitor":
        value = 1.11
    elif kind == "training":
        value = 1.09
    else:
        value = 1.08
    return 1.0 + (value - 1.0) * GROUP_MARKUP_SCALE


def _offer_value(rate, rooms):
    return (0.98 * rate - 95.0) * sum(rooms)


def _safe_offer(q, rooms, rate, until, release, deposit, fee, firm):
    """Return a schema-valid offer or None."""
    try:
        first = int(q["first"])
        close = int(q["close"])
        opened = int(q.get("opened", 1))
        req = [int(x) for x in q["rooms"]]
        rooms = [int(x) for x in rooms]
        rate = int(rate)
        until = int(until)
        release = int(release)
        deposit = int(deposit)
        fee = int(fee)
    except (KeyError, TypeError, ValueError):
        return None
    if len(rooms) != len(req) or not 2 <= len(rooms) <= 4:
        return None
    if any(x < 0 or x > r for x, r in zip(rooms, req)):
        return None
    if sum(rooms) <= 0:
        return None
    if rate < 1 or rate > 9007199254740991:
        return None
    if deposit > 9007199254740991 or fee > 9007199254740991:
        return None
    if until < opened or until > close or until >= first:
        return None
    if release < until or release >= first:
        return None
    if fee < 0 or deposit < fee or deposit > rate:
        return None
    return {
        "id": str(q["id"]),
        "firm": bool(firm),
        "rooms": rooms,
        "rate": rate,
        "until": until,
        "release": release,
        "deposit": deposit,
        "fee": fee,
    }


def _reply(q):
    r = q.get("reply")
    return r if isinstance(r, dict) else None


def _is_counter(reply):
    return bool(reply) and reply.get("status") == "counter"


def _is_firm_reply(reply):
    return bool(reply) and reply.get("status") == "firm"


def _is_terms_reply(reply):
    return bool(reply) and reply.get("status") == "terms"


def _reply_signature(reply):
    if not isinstance(reply, dict):
        return None
    return tuple(sorted((str(k), str(v)) for k, v in reply.items()))


def _remember_reply(iq, reply, day, force=False):
    if not isinstance(reply, dict):
        return
    sig = _reply_signature(reply)
    # The same reply is normally visible twice: once as yesterday's receipt
    # event and once in the inquiry.  Count it only once.  A receipt event is
    # authoritative even when its text equals an earlier reply.
    if iq.get("reply_sig") == sig and (not force or iq.get("reply_day") == day):
        return
    iq["reply"] = dict(reply)
    iq["reply_sig"] = sig
    iq["reply_day"] = day
    iq["reply_used_sig"] = None
    if reply.get("status") == "counter":
        iq["counter"] = dict(reply)
        iq["counter_day"] = day
    elif reply.get("status") == "firm":
        iq["firm_reply"] = True
    elif reply.get("status") == "terms":
        iq["terms_count"] = iq.get("terms_count", 0) + 1


def _process_receipt(obs, day):
    receipt = obs.get("receipt")
    if not isinstance(receipt, dict):
        return
    for ev in receipt.get("actions", []) or []:
        if not isinstance(ev, dict):
            continue
        gid = ev.get("id")
        if not gid:
            continue
        iq = _STATE["inq"].setdefault(gid, {"id": gid})
        status = ev.get("status")
        # Keep a record of a quote which occupied rooms during yesterday's
        # sales even when it expired, was signed, or was confirmed at close:
        # demand feedback for yesterday must still exclude those rooms.  It is
        # removed only when the quote never held, was returned early, went to
        # another hotel, or our attempted replacement was rejected as binding.
        if status in ("unavailable", "revise", "elsewhere", "binding"):
            _STATE["last_firm_by_id"].pop(gid, None)
        if status in ("unavailable", "binding"):
            # The submitted scheme did not take effect, so it must not become
            # the negotiation anchor on the following day.
            iq["last_offer"] = None
            iq["last_offer_day"] = -99
            iq["last_firm"] = False
            # The attempted scheme was never sent, so the buyer's reply was
            # not consumed and may be answered again on the next opening.
            iq["reply_used_sig"] = None
        if status in ("reply", "revise"):
            _remember_reply(iq, ev.get("reply"), day - 1, force=True)
            if status == "revise":
                iq["revise_count"] = iq.get("revise_count", 0) + 1
                iq["held"] = None
        elif status == "signed":
            iq["signed"] = True
            iq["signed_day"] = day - 1
            if isinstance(ev.get("offer"), dict):
                iq["signed_offer"] = dict(ev["offer"])
        elif status == "confirmed":
            iq["confirmed"] = True
            iq["confirmed_day"] = day - 1
            iq["confirmed_rooms"] = list(ev.get("rooms", []))
        elif status in ("elsewhere", "expired"):
            # These two events terminate an unsigned project.  `closed` is
            # different: it only says that a submitted scheme was outside the
            # project's current validity window and must not make the project
            # permanently ineligible.
            iq["closed"] = True
            iq["closed_status"] = status
        elif status == "closed":
            _STATE["last_firm_by_id"].pop(gid, None)
            iq["last_offer"] = None
            iq["last_offer_day"] = -99
            iq["last_firm"] = False
            iq["reply_used_sig"] = None
        elif status == "released":
            iq["held"] = None
            iq["released_count"] = iq.get("released_count", 0) + 1
        elif status == "held":
            iq["held"] = True
        elif status == "unavailable":
            iq["unavailable_count"] = iq.get("unavailable_count", 0) + 1
            iq["unavailable_night"] = ev.get("night")


def _update_inquiries(obs, day):
    present = set()
    for q in obs.get("inquiries", []) or []:
        if not isinstance(q, dict) or "id" not in q:
            continue
        gid = str(q["id"])
        present.add(gid)
        iq = _STATE["inq"].setdefault(gid, {"id": gid})
        iq["seen_day"] = day
        iq["first"] = _num(q.get("first"), 0)
        iq["close"] = _num(q.get("close"), 0)
        iq["opened"] = _num(q.get("opened"), day)
        iq["target"] = _num(q.get("target"), 1)
        iq["kind"] = q.get("kind", "")
        iq["req"] = list(q.get("rooms", []) or [])
        iq["current"] = q
        iq["held_current"] = q.get("held")
        if q.get("held") is not None:
            iq["held"] = True
        else:
            # A held offer which disappeared is no longer binding.  The
            # receipt normally explains why; retain negotiation memory.
            if iq.get("held") is True:
                iq["held"] = None
        if q.get("reply") is not None:
            # If no receipt event was supplied, a reply shown immediately
            # after our previous action is still treated as new.
            force = (iq.get("last_offer_day") == day - 1 and
                     iq.get("reply_day") != day - 1 and
                     iq.get("reply_used_sig") != _reply_signature(q.get("reply")))
            _remember_reply(iq, q.get("reply"), day - 1 if force else day, force=force)
        if q.get("held") is not None:
            iq["signed"] = bool(iq.get("signed", False))
    for gid, iq in _STATE["inq"].items():
        if gid not in present and iq.get("seen_day", 0) < day:
            # It may merely be hidden after signing/closing; do not submit it.
            iq["absent"] = True


def _update_nights(obs, day):
    receipt = obs.get("receipt")
    pickup = receipt.get("pickup", []) if isinstance(receipt, dict) else []
    has_pickup = isinstance(receipt, dict) and isinstance(receipt.get("pickup"), list)
    for b in obs.get("board", []) or []:
        if not isinstance(b, dict):
            continue
        n = _num(b.get("night"), 0)
        if n < 15 or n > 24:
            continue
        st = _STATE["night"].setdefault(n, {"adj": 1.0, "ema": 0.0, "zero": 0, "hist": []})
        if not has_pickup:
            # There is no demand observation on handover day (or when a
            # caller omits the receipt); never interpret that as zero pickup.
            continue
        p = _num(pickup[n - 15], 0) if n - 15 < len(pickup) else 0
        prev_free = _STATE["free_prev"].get(n, _num(b.get("free"), CAPACITY))
        old_rate = _STATE["last_rates"].get(n, _num(b.get("rate"), 648))
        st["hist"].append((day - 1, old_rate, p, prev_free))
        if len(st["hist"]) > 40:
            st["hist"] = st["hist"][-40:]
        st["ema"] = p if not st["hist"][:-1] else 0.55 * p + 0.45 * st.get("ema", p)
        # Feedback is deliberately gentle: a single noisy day should not
        # make the public rate jump, while persistent demand is followed.
        current_free = max(0, _num(b.get("free"), 0))
        held_prev = 0
        for rec in _STATE["last_firm_by_id"].values():
            if isinstance(rec, dict) and _num(rec.get("day"), -1) == day - 1:
                # Only quotes issued yesterday must be deducted from
                # yesterday's opening stock.  Older held/signed blocks were
                # already absent from prev_free and must not be deducted twice.
                first = _num(rec.get("first"), 0)
                rooms = rec.get("rooms", [])
                if first <= n < first + len(rooms):
                    held_prev += max(0, _num(rooms[n - first], 0))
        available_prev = max(0, prev_free - held_prev)
        observed_available = current_free + p
        # With no rooms actually offered to transient guests, zero pickup is
        # not evidence of weak demand.  This happens when yesterday's firm
        # quotes consumed the remaining inventory.
        if available_prev <= 0 or observed_available <= 0:
            st["last_pickup"] = p
            st["last_free"] = 0
            st["last_rate"] = old_rate
            continue
        # Releases can increase today's free stock, so cap the observation by
        # yesterday's post-quote sellable stock.
        denom = max(20.0, float(min(available_prev, observed_available)))
        ratio = p / denom
        if "ema_ratio" not in st:
            st["ema_ratio"] = ratio
        else:
            st["ema_ratio"] = 0.60 * ratio + 0.40 * st.get("ema_ratio", ratio)
        if p <= 0:
            st["zero"] = st.get("zero", 0) + 1
        else:
            st["zero"] = 0
        if ratio >= 0.10:
            st["adj"] *= 1.0 + 0.07 * FEEDBACK_UP
        elif ratio >= 0.05:
            st["adj"] *= 1.0 + 0.035 * FEEDBACK_UP
        elif ratio >= 0.02:
            st["adj"] *= 1.0 + 0.012 * FEEDBACK_UP
        elif ratio < 0.004:
            st["adj"] *= 1.0 - 0.035 * FEEDBACK_DOWN
        elif ratio < 0.01:
            st["adj"] *= 1.0 - 0.015 * FEEDBACK_DOWN
        st["adj"] = _clamp(st["adj"], 0.62, 1.75)
        st["last_pickup"] = p
        st["last_free"] = int(denom)
        st["last_rate"] = old_rate


def _reference_rate(night, board, bulletin):
    peers = board.get("peers", []) if isinstance(board, dict) else []
    vals = [_num(x, 0) for x in peers if _num(x, 0) > 0]
    if vals:
        avg = sum(vals) / float(len(vals))
        low = min(vals)
        # Being close to the cheaper peer is useful, but do not blindly
        # undercut a very cheap outlier.
        ref = 0.55 * avg + 0.45 * low
    else:
        ref = 648.0
    idx = _num((bulletin or {}).get("index"), 100)
    idx_factor = _clamp(math.sqrt(max(1.0, idx) / 100.0), 0.82, 1.28)
    return ref * REFERENCE_SCALE * _event_factor(night) * idx_factor


def _group_pressure(obs, day):
    """Potential unsigned group demand by stay night.

    Held/signed blocks are already excluded from `free`; only unquoted demand
    is counted here.  A reply makes a project more credible than a cold
    inquiry, while a project at its closing day is still actionable.
    """
    pressure = {n: 0.0 for n in NIGHTS}
    for q in obs.get("inquiries", []) or []:
        if not isinstance(q, dict) or q.get("held") is not None:
            continue
        gid = str(q.get("id"))
        iq = _STATE["inq"].get(gid, {})
        if iq.get("signed") or iq.get("confirmed") or iq.get("closed"):
            continue
        first = _num(q.get("first"), 0)
        opened = _num(q.get("opened"), 1)
        close = _num(q.get("close"), 0)
        if day < opened or day > close or first <= day:
            continue
        reply = q.get("reply")
        weight = 0.55
        fresh_reply = (isinstance(reply, dict) and
                       _reply_signature(reply) != iq.get("reply_used_sig"))
        if fresh_reply:
            weight = 1.0 if reply.get("status") in ("counter", "firm") else 0.8
        elif isinstance(iq.get("last_offer"), dict):
            # A project which has already received a proposal but no new
            # answer is less credible than a new inquiry; do not let chronic
            # silence permanently inflate public rates.
            weight = STALE_PRESSURE_WEIGHT
        if close <= day + 1:
            weight = min(1.0, weight + 0.15)
        for i, x in enumerate(q.get("rooms", []) or []):
            n = first + i
            if n in pressure:
                pressure[n] += weight * max(0, _num(x, 0))
    return pressure


def _choose_rates(obs, day):
    board_by_night = {}
    for b in obs.get("board", []) or []:
        if isinstance(b, dict):
            board_by_night[_num(b.get("night"), 0)] = b
    bulletin = obs.get("bulletin") if isinstance(obs.get("bulletin"), dict) else {}
    pressure = _group_pressure(obs, day)
    rates = {}
    for n, b in board_by_night.items():
        if n < day or n < 15 or n > 24:
            continue
        st = _STATE["night"].setdefault(n, {"adj": 1.0, "ema": 0.0, "zero": 0, "hist": []})
        free = _num(b.get("free"), 0)
        sold = _num(b.get("sold"), 0)
        signed = _num(b.get("signed"), 0)
        quoted = _num(b.get("quoted"), 0)
        ref = _reference_rate(n, b, bulletin)
        adj = st.get("adj", 1.0)
        lead = n - day
        free_frac = free / float(CAPACITY)
        # Scarcity premium.  The premium is capped because a very high public
        # rate can suppress the last useful pickup.
        if free_frac <= 0.04:
            adj *= 1.0 + 0.16 * SCARCITY_GAIN
        elif free_frac <= 0.10:
            adj *= 1.0 + 0.10 * SCARCITY_GAIN
        elif free_frac <= 0.20:
            adj *= 1.0 + 0.05 * SCARCITY_GAIN
        elif free_frac >= 0.80 and lead > 5:
            adj *= 0.97
        # Last-minute inventory is perishable.  Discount only when there is
        # meaningful inventory left; otherwise preserve the premium.
        if lead <= 0:
            if free >= 180:
                adj *= 1.0 - 0.28 * LASTMINUTE_GAIN
            elif free >= 100:
                adj *= 1.0 - 0.20 * LASTMINUTE_GAIN
            elif free >= 40:
                adj *= 1.0 - 0.10 * LASTMINUTE_GAIN
            elif free >= 15:
                adj *= 0.97
        elif lead == 1:
            if free >= 180:
                adj *= 1.0 - 0.14 * LASTMINUTE_GAIN
            elif free >= 100:
                adj *= 1.0 - 0.08 * LASTMINUTE_GAIN
        elif lead == 2 and free >= 220:
            adj *= 0.96
        # If no pickup has arrived for several days, lean toward the market.
        if st.get("zero", 0) >= 3 and free_frac > 0.25:
            adj *= 1.0 - 0.06 * ZERO_STREAK_GAIN
        # Keep an unprotected public value for firm-offer comparisons.  Using
        # the protected price there would make group demand raise its own
        # opportunity cost and could reject the very group it protects.
        opportunity_floor = ARRIVAL_RATE_FLOOR if lead <= 0 else FUTURE_RATE_FLOOR
        st["opportunity_rate"] = int(_clamp(round(ref * adj), opportunity_floor, 2400))
        # Protect rooms which credible group demand can still use.  This is
        # especially important before a first intent has become a firm quote:
        # public pickup is irreversible, whereas group demand is not yet held.
        coverage = pressure.get(n, 0.0) / float(max(1, free))
        if coverage >= 1.5:
            adj *= 1.0 + 0.10 * GROUP_PROTECTION_GAIN
        elif coverage >= 0.8:
            adj *= 1.0 + 0.06 * GROUP_PROTECTION_GAIN
        elif coverage >= 0.4:
            adj *= 1.0 + 0.03 * GROUP_PROTECTION_GAIN
        rate = int(round(ref * adj))
        # A room is worth selling at a low positive contribution, but avoid
        # absurd prices and preserve a sensible floor in normal periods.
        floor = ARRIVAL_RATE_FLOOR if lead <= 0 else FUTURE_RATE_FLOOR
        rate = int(_clamp(rate, floor, 2400))
        rates[str(n)] = max(1, rate)
    return rates


def _rooms_for(q, free, preserve=False, cap_rooms=None):
    req = q.get("rooms", [])
    first = _num(q.get("first"), 0)
    out = []
    for i, x in enumerate(req):
        n = first + i
        avail = max(0, _num(free.get(n), 0))
        wanted = max(0, _num(x, 0))
        if isinstance(cap_rooms, (list, tuple)) and i < len(cap_rooms):
            # A reply applies to the block in our previous proposal.  Never
            # silently enlarge a partial proposal when inventory reappears.
            wanted = min(wanted, max(0, _num(cap_rooms[i], 0)))
        out.append(min(wanted, avail))
    if sum(out) <= 0:
        return None
    # Partial coverage is explicitly allowed.  Preserve the largest legal
    # vector instead of flattening it: zero on one night must not discard
    # valuable coverage on the remaining nights.
    return out


def _firm_economics(offer, first):
    """Return group value, public opportunity value and the required hurdle."""
    rooms = offer.get("rooms", [])
    value = _offer_value(_num(offer.get("rate"), 0), rooms)
    transient_value = 0.0
    ratios = []
    for i, x in enumerate(rooms):
        if x <= 0:
            continue
        n = first + i
        night_state = _STATE["night"].get(n, {})
        public_rate = _num(night_state.get("opportunity_rate"), 648)
        transient_value += max(0.0, 0.89 * public_rate - 95.0) * x
        if "ema_ratio" in night_state:
            ratios.append(night_state.get("ema_ratio", 0.02))
    demand_ratio = sum(ratios) / float(len(ratios)) if ratios else 0.02
    hurdle = FIRM_VALUE_RATIO * _clamp(0.85 + 3.0 * demand_ratio, 0.55, 1.25)
    return value, transient_value, hurdle


def _candidate_offer(q, day, free, board_by_night):
    """Build one negotiation offer for an active inquiry."""
    gid = str(q.get("id"))
    iq = _STATE["inq"].setdefault(gid, {"id": gid})
    first = _num(q.get("first"), 0)
    close = _num(q.get("close"), 0)
    opened = _num(q.get("opened"), 1)
    target = max(1, _num(q.get("target"), 1))
    kind = q.get("kind", "")
    reply = _reply(q)
    if day < opened or day > close or first <= day:
        return None
    max_until = min(close, first - 1)
    if max_until < day or max_until < opened:
        return None
    last = iq.get("last_offer")
    last_day = iq.get("last_offer_day", -99)
    # A reply may have been received for a previous offer.  The observation's
    # reply is preferred; fall back to remembered data if needed.
    if reply is None:
        reply = iq.get("reply")
    if (isinstance(reply, dict) and
            _reply_signature(reply) == iq.get("reply_used_sig")):
        # This is the old reply to which we already responded.  It remains in
        # the inquiry after the resulting quote expires, but is not a new
        # instruction to repeat the same quote.
        reply = None
    status = reply.get("status") if isinstance(reply, dict) else None

    # Default terms are buyer-friendly but still collect a small retention fee
    # on the first exploratory contact.
    rate = int(round(target * _kind_markup(kind)))
    if any(first + i in EVENT_NIGHTS for i in range(len(q.get("rooms", []) or []))):
        rate = int(round(rate * (1.0 + GROUP_EVENT_MARKUP)))
    rate = max(1, rate)
    # Deposit has no direct effect on score; keep it modest to reduce the
    # chance of a terms objection.  A small retention fee can still earn
    # revenue when a signed block is later reduced.
    deposit = int(round(rate * DEPOSIT_FRACTION))
    fee = int(round(rate * FEE_FRACTION))
    until = max_until
    # An earlier list day gives released rooms a chance to be resold.  Keep it
    # reasonably close to arrival so the first intent is not needlessly harsh.
    release = max(until, first - INITIAL_RELEASE_LEAD)
    release = min(release, first - 1)
    firm = False

    if status == "counter":
        # A counter is the strongest available signal of the buyer's feasible
        # terms.  Match it rather than trying to squeeze another yuan.
        rate = max(1, _num(reply.get("rate"), target))
        deposit = max(0, _num(reply.get("deposit"), 0))
        # A counter does not mention the retention fee.  Reaching a counter
        # means terms were not the blocker, so retain the previous fee when
        # the proposed deposit can still cover it.
        fee = 0
        if isinstance(last, dict):
            fee = min(max(0, _num(last.get("fee"), 0)), deposit)
        list_day = _num(reply.get("list_day"), first - 1)
        review_by = _num(reply.get("review_by"), day)
        until = max(day, review_by)
        if list_day >= day:
            # Validity cannot extend beyond the requested list day, because
            # release must not precede validity.  An earlier cutoff still
            # gives the buyer its requested confirmation schedule.
            until = min(until, list_day)
        until = min(max_until, until)
        release = max(until, min(first - 1, max(day, list_day)))
        firm = True
    elif status == "firm":
        # The buyer accepted the substance of the last intent.  Reuse it.
        if isinstance(last, dict):
            rate = max(1, _num(last.get("rate"), rate))
            deposit = max(0, _num(last.get("deposit"), deposit))
            fee = max(0, _num(last.get("fee"), fee))
            release = _num(last.get("release"), first - 1)
        until = min(max_until, max(day, day + FIRM_HOLD_DAYS))
        release = max(until, min(first - 1, release))
        firm = True
    elif status == "terms":
        # Terms feedback usually concerns deposit/fee/release.  Remove all
        # optional charges and use the latest release date, then let the next
        # reply identify whether price also needs to move.
        if isinstance(last, dict):
            rate = max(1, _num(last.get("rate"), rate))
            # First make every non-price term maximally buyer-friendly.  If
            # the buyer still asks for terms, price is the remaining likely
            # obstacle, so step it down on subsequent rounds.
        deposit = 0
        fee = 0
        iq["zero_terms"] = True
        until = max_until
        # Terms feedback normally concerns charges or the list date.  Give
        # the latest legal list date immediately; waiting another round only
        # delays a potentially valuable firm request.
        release = first - 1
        iq["late_release"] = True
        firm = (max_until <= day + 1)
        if firm:
            until = max_until
    else:
        # No reply yet (or an old reply).  Walk the price down slowly, while
        # making terms progressively friendlier.  Near the deadline, stop
        # spending a day on an intent and make a firm offer directly.
        if isinstance(last, dict):
            old_rate = max(1, _num(last.get("rate"), rate))
            retries = max(0, day - last_day)
            rate = int(round(old_rate * (0.965 if retries <= 1 else 0.94)))
            counter = iq.get("counter")
            if isinstance(counter, dict):
                anchor = max(1, _num(counter.get("rate"), target))
                # A buyer-proposed price is already a strong signal.  Allow a
                # small final concession, but never jump back above it or
                # undercut it by more than three percent.
                floor_rate = min(anchor, max(int(round(target * 0.90)),
                                              int(round(anchor * 0.97))))
            else:
                # Without a counter, the stated target is the natural floor;
                # going below it before the deadline gives value away.
                floor_rate = max(1, int(round(target)))
            rate = max(floor_rate, rate)
            # Never reintroduce a charge which an earlier terms round removed.
            if iq.get("zero_terms") or retries >= 2:
                deposit = 0
                fee = 0
            if iq.get("late_release"):
                release = first - 1
        if close <= day + 1 or max_until <= day + 1:
            # At the final opportunity use the strongest accepted anchor:
            # the buyer's latest concrete counter when one exists, otherwise
            # its stated target.  Never replace a lower counter with target.
            counter = iq.get("counter")
            if isinstance(counter, dict):
                rate = max(1, _num(counter.get("rate"), target))
            else:
                rate = max(1, int(round(target)))
            firm = True
            until = max(day, max_until)
            release = first - 1
            # At the deadline acceptance is worth more than a speculative
            # retention fee or deposit requirement.
            deposit = 0
            fee = 0
        elif isinstance(last, dict) and last.get("firm"):
            # A prior firm offer expired or was returned.  A direct, slightly
            # cheaper firm offer is preferable to another silent intent.
            rate = max(floor_rate, int(round(rate * 0.97)))
            firm = True
            until = min(max_until, day + 1)
            release = max(until, min(first - 1, first - 1))

    # Ensure a firm quote does not accidentally carry a zero/negative term.
    if until < day:
        until = day
    if until > max_until:
        until = max_until
    if release < until:
        release = until
    if release >= first:
        release = first - 1
    if deposit < fee:
        deposit = fee
    if deposit > rate:
        deposit = rate
        fee = min(fee, deposit)

    room_cap = None
    if isinstance(last, dict) and status in ("counter", "firm", "terms"):
        room_cap = last.get("rooms")
    elif isinstance(last, dict) and last.get("firm"):
        room_cap = last.get("rooms")
    rooms = _rooms_for(q, free, preserve=firm, cap_rooms=room_cap)
    if rooms is None:
        return None
    offer = _safe_offer(q, rooms, rate, until, release, deposit, fee, firm)
    if offer is None:
        return None
    # Do not spend scarce inventory on a low-value firm quote when the public
    # transient alternative is materially better.  Intents remain free.
    if firm:
        value, transient_value, hurdle = _firm_economics(offer, first)
        # There is no fixed cost per group, so a small block is not a reason
        # to accept negative contribution.  Reject it before comparing it
        # with the public-room opportunity value.
        if value <= 0 or value < hurdle * transient_value:
            return None
    return offer


def _offer_priority(offer, q, day):
    rooms = offer["rooms"]
    total = max(1, sum(rooms))
    first = _num(q.get("first"), 0)
    event = sum(x for i, x in enumerate(rooms)
                if first + i in EVENT_NIGHTS)
    urgency = 1.0 + (0.35 if offer["firm"] else 0.0)
    if q.get("close", 99) <= day + 2:
        urgency += 0.25
    if offer["firm"]:
        value, transient_value, hurdle = _firm_economics(offer, first)
        # Scarcity is allocated by surplus per room rather than block size;
        # otherwise a large, mediocre block can crowd out several better ones.
        score = max(0.0, value - hurdle * transient_value) / float(total)
    else:
        score = _offer_value(offer["rate"], rooms)
    return score * urgency * (1.0 + 0.25 * event / float(total)) + 1e-6 * total


def _choose_offers(obs, day, rates=None):
    free = {}
    board_by_night = {}
    rates = rates if isinstance(rates, dict) else {}
    for b in obs.get("board", []) or []:
        if not isinstance(b, dict):
            continue
        n = _num(b.get("night"), 0)
        if str(n) in rates:
            b = dict(b)
            b["rate"] = rates[str(n)]
        board_by_night[n] = b
        free[n] = max(0, _num(b.get("free"), 0))
    candidates = []
    for q in obs.get("inquiries", []) or []:
        if not isinstance(q, dict) or q.get("held") is not None:
            continue
        gid = str(q.get("id"))
        iq = _STATE["inq"].setdefault(gid, {"id": gid})
        if iq.get("signed") or iq.get("confirmed") or iq.get("closed"):
            continue
        if q.get("reply") is None and iq.get("reply") is not None:
            # Keep a remembered reply available to the candidate builder.
            q = dict(q)
            q["reply"] = iq.get("reply")
        offer = _candidate_offer(q, day, free, board_by_night)
        if offer is not None:
            candidates.append((offer, q))

    # Firm offers consume inventory and therefore need a deterministic value
    # order.  Intents do not consume inventory and are appended afterwards.
    firm = [(o, q) for o, q in candidates if o["firm"]]
    soft = [(o, q) for o, q in candidates if not o["firm"]]
    firm.sort(key=lambda t: _offer_priority(t[0], t[1], day), reverse=True)
    soft.sort(key=lambda t: _offer_priority(t[0], t[1], day), reverse=True)
    result = []
    used = set()
    for offer, q in firm:
        if offer["id"] in used:
            continue
        # Recheck capacity after earlier firm offers in this action.
        first = _num(q.get("first"), 0)
        rooms = []
        for i, x in enumerate(offer["rooms"]):
            n = first + i
            rooms.append(min(x, free.get(n, 0)))
        if sum(rooms) <= 0:
            continue
        offer = dict(offer)
        offer["rooms"] = rooms
        # A partial vector can be valid, but the rooms which remain after
        # earlier allocations may have a different mix of opportunity costs.
        if _safe_offer(q, rooms, offer["rate"], offer["until"], offer["release"],
                       offer["deposit"], offer["fee"], True) is None:
            continue
        value, transient_value, hurdle = _firm_economics(offer, first)
        if value <= 0 or value < hurdle * transient_value:
            continue
        for i, x in enumerate(rooms):
            free[first + i] = max(0, free.get(first + i, 0) - x)
        result.append(offer)
        used.add(offer["id"])
    for offer, q in soft:
        if offer["id"] in used:
            continue
        first = _num(q.get("first"), 0)
        rooms = [min(x, free.get(first + i, 0))
                 for i, x in enumerate(offer["rooms"])]
        if sum(rooms) <= 0:
            continue
        offer = dict(offer)
        offer["rooms"] = rooms
        if _safe_offer(q, rooms, offer["rate"], offer["until"],
                       offer["release"], offer["deposit"], offer["fee"],
                       False) is None:
            continue
        result.append(offer)
        used.add(offer["id"])
    # Action memory is written exactly once in _remember_action().
    return result[:42]


def _remember_action(obs, day, rates, offers):
    _STATE["round"] = day
    _STATE["last_rates"] = dict(rates)
    for b in obs.get("board", []) or []:
        if isinstance(b, dict):
            n = _num(b.get("night"), 0)
            _STATE["free_prev"][n] = max(0, _num(b.get("free"), 0))
    for o in offers:
        iq = _STATE["inq"].setdefault(o["id"], {"id": o["id"]})
        if o.get("firm"):
            _STATE["last_firm_by_id"][o["id"]] = {
                "day": day,
                "first": _num(iq.get("first"), 0),
                "rooms": list(o.get("rooms", [])),
            }
        iq["last_offer"] = dict(o)
        iq["last_offer_day"] = day
        iq["offer_count"] = iq.get("offer_count", 0) + 1
        iq["last_firm"] = bool(o["firm"])
        iq["reply_used_sig"] = iq.get("reply_sig")


def _decide(observation):
    """Return the action for one opening observation."""
    if not isinstance(observation, dict):
        return {}
    day = _num(observation.get("round"), 1)
    if day <= 0:
        day = 1
    if day == 1 or day <= _STATE.get("round", 0):
        _reset()
    _STATE["round"] = day
    _process_receipt(observation, day)
    _update_inquiries(observation, day)
    _update_nights(observation, day)
    rates = _choose_rates(observation, day)
    offers = _choose_offers(observation, day, rates)
    _remember_action(observation, day, rates, offers)
    action = {}
    if rates:
        action["rates"] = rates
    if offers:
        action["offers"] = offers
    return action


def decide(observation):
    """Public entry point with a last-resort valid-action fallback."""
    try:
        return _decide(observation)
    except Exception:
        # A crash invalidates the whole market, whereas an empty action is a
        # legal no-op.  Clear possibly corrupted memory so a later valid
        # observation can recover.  Normal observations never use this path.
        _reset()
        return {}


if __name__ == "__main__":
    # A tiny smoke test; the evaluator imports decide instead.
    sample = {
        "round": 1, "rounds": 24,
        "board": [{"night": n, "free": 500, "quoted": 0, "signed": 0,
                   "sold": 0, "rate": 648, "peers": [620, 660]} for n in NIGHTS],
        "inquiries": [], "bulletin": {"issued": 1, "index": 100}, "receipt": {},
    }
    print(decide(sample))
