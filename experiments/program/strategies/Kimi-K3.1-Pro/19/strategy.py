"""Group negotiation and transient pricing policy for the convention hotel.

Only the Python standard library is used.  All market-specific memory is kept in
this process; observations themselves remain the authoritative source of state.
"""

import math


PEAK = {17, 18, 22, 23}
STATE = {}


def _reset():
    STATE.clear()
    STATE.update({"day": 0, "offers": {}, "replies": {}, "previous": {}, "pickup": [0] * 10})


def _integer(value, default=0):
    try:
        if isinstance(value, bool):
            return default
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def _clamp(value, low, high):
    return max(low, min(high, value))


def _transient_rates(obs, day, board):
    """Peer-aware rate ladder, with occupancy and latest-pickup corrections."""
    bulletin = obs.get("bulletin") or {}
    index = _integer(bulletin.get("index"), 100)
    demand_factor = _clamp(index / 100.0, 0.70, 1.40) ** 0.22
    rates = {}
    previous = STATE.get("previous", {})
    pickup = STATE.get("pickup", [0] * 10)

    for night in board:
        try:
            n = _integer(night.get("night"))
            if n < 15 or n > 24:
                continue
            old = max(1, _integer(night.get("rate"), 648))
            peers = [_integer(p) for p in (night.get("peers") or [])]
            peers = [p for p in peers if 100 <= p <= 5000]
            anchor = (sum(peers) / len(peers)) if peers else float(old)
            # Do not let a single unusual peer publication erase all memory of
            # our own workable price.
            anchor = 0.50 * anchor + 0.50 * old
            lead = n - day
            free = max(0, _integer(night.get("free")))
            sold = max(0, _integer(night.get("sold")))
            signed = max(0, _integer(night.get("signed")))
            quoted = max(0, _integer(night.get("quoted")))
            occupied = sold + signed + 0.65 * quoted
            occ = _clamp(occupied / 500.0, 0.0, 1.0)
            peak = n in PEAK

            if peak:
                if lead >= 10:
                    factor = 1.08
                elif lead >= 7:
                    factor = 1.10
                elif lead >= 4:
                    factor = 1.13
                elif lead >= 2:
                    factor = 1.14
                elif lead == 1:
                    factor = 1.08
                else:
                    factor = 1.00
            else:
                if lead >= 10:
                    factor = 0.99
                elif lead >= 7:
                    factor = 1.00
                elif lead >= 4:
                    factor = 1.01
                elif lead >= 2:
                    factor = 0.98
                elif lead == 1:
                    factor = 0.90
                else:
                    factor = 0.80

            # Compression deserves a premium.  Conversely, do not take an
            # empty non-peak room into its final two selling days at rack rate.
            if lead >= 10:
                expected = 0.25
            elif lead >= 7:
                expected = 0.34
            elif lead >= 5:
                expected = 0.43
            elif lead >= 3:
                expected = 0.54
            elif lead == 2:
                expected = 0.64
            elif lead == 1:
                expected = 0.74
            else:
                expected = 0.84
            gap = occ - expected
            if gap > 0.24:
                factor *= 1.16
            elif gap > 0.11:
                factor *= 1.08
            elif gap < -0.25 and lead <= 8:
                factor *= 0.86
            elif gap < -0.13 and lead <= 6:
                factor *= 0.93

            if lead == 1:
                if occ < 0.40:
                    factor *= 0.86
                elif occ < 0.58:
                    factor *= 0.94
                elif occ > 0.88:
                    factor *= 1.13
            elif lead <= 0:
                if occ < 0.42:
                    factor *= 0.82
                elif occ < 0.60:
                    factor *= 0.91
                elif occ < 0.78:
                    factor *= 0.98
                elif occ > 0.90:
                    factor *= 1.10

            proposed = anchor * factor * demand_factor

            # Yesterday's pickup is especially informative close to arrival.
            # Use a bounded correction so one Poisson-like observation cannot
            # whip the public price around.
            prev = previous.get(str(n)) or previous.get(n) or {}
            old_lead = _integer(prev.get("lead"), lead + 1)
            old_free = _integer(prev.get("free"), 0)
            got = max(0, _integer(pickup[n - 15] if 0 <= n - 15 < len(pickup) else 0))
            if old_lead <= 8 and old_free > 0:
                share = got / float(old_free)
                if share > 0.34:
                    proposed *= 1.13
                elif share > 0.17:
                    proposed *= 1.07
                elif got == 0:
                    proposed *= 0.90
                elif share < 0.025 and old_lead <= 2:
                    proposed *= 0.95

            # Price discovery is useful, but large daily jumps are not.
            proposed = _clamp(proposed, old * 0.82, old * 1.18)
            floor = 398 if not peak else 438
            if lead <= 0:
                floor = 368 if not peak else 408
            rates[str(n)] = int(_clamp(int(round(proposed)), floor, 1250))
        except Exception:
            # Omitting a rate is always valid and retains the prior listing.
            continue
    return rates


def _ask_rate(inquiry):
    target = max(120, _integer(inquiry.get("target"), 540))
    kind = inquiry.get("kind")
    premium = 1.10 if kind == "organizer" else (1.12 if kind == "exhibitor" else 1.08)
    return int(math.ceil(target * premium))


def _group_cap(n, day, sold, index):
    lead = n - day
    if n in PEAK:
        if lead > 8:
            cap = 250
        elif lead > 4:
            cap = 290
        elif lead > 2:
            cap = 340
        else:
            cap = 395
        # If retail bookings are already strong, protect the compression.
        cap -= max(0, sold - 235)
    else:
        if lead > 8:
            cap = 385
        elif lead > 4:
            cap = 405
        elif lead > 2:
            cap = 435
        else:
            cap = 465
        cap -= max(0, sold - 210)
    if index >= 112 and n in PEAK:
        cap -= 18
    elif index <= 90:
        cap += 18
    return int(_clamp(cap, 100, 475))


def _terms(inquiry, memory, day, formal, effective_reply=None):
    """Construct terms and always clamp them to the inquiry's hard bounds."""
    first = _integer(inquiry.get("first"))
    close = _integer(inquiry.get("close"), day)
    opened = _integer(inquiry.get("opened"), day)
    last_day = min(close, first - 1)
    if last_day < day or last_day < opened:
        return None
    reply = effective_reply if effective_reply is not None else (inquiry.get("reply") or {})
    status = reply.get("status")
    last = (memory or {}).get("offer") or {}
    target = max(120, _integer(inquiry.get("target"), 540))

    if status == "counter" and formal:
        rate = max(120, _integer(reply.get("rate"), target))
    elif status == "firm" and formal:
        rate = max(120, _integer(last.get("rate"), _ask_rate(inquiry)))
    elif formal:
        if status == "terms":
            rate = target
        elif last and not last.get("firm", False):
            # A modest concession after an unanswered indication, not a race
            # below the buyer's stated target.
            rate = max(target, int(round(_integer(last.get("rate"), target) * 0.96)))
        else:
            rate = target
    else:
        rate = _ask_rate(inquiry)

    if not formal:
        until = min(last_day, day + 1)
    else:
        review_by = _integer(reply.get("review_by"), day)
        if status == "counter" and review_by >= day and not reply.get("remembered"):
            until = min(last_day, review_by)
        elif status == "counter" and reply.get("remembered"):
            until = min(last_day, day + (0 if day >= last_day else 1))
        else:
            until = min(last_day, max(day, day + 2))
    until = max(day, until)

    suggested_release = _integer(reply.get("list_day"), 0) if status == "counter" else 0
    if suggested_release <= 0:
        suggested_release = _integer(last.get("release"), 0) if status == "firm" else 0
    if suggested_release <= 0:
        suggested_release = first - 2
    release = int(_clamp(suggested_release, until, first - 1))

    if status == "counter" and formal:
        deposit = max(0, _integer(reply.get("deposit"), int(rate * 0.20)))
    elif status == "firm" and formal and last:
        deposit = max(0, _integer(last.get("deposit"), int(rate * 0.20)))
    else:
        deposit = int(round(rate * 0.20))
    deposit = int(_clamp(deposit, 0, rate))
    # Attrition protection is valuable but kept small enough not to dominate
    # the buyer's rate/deposit negotiation.
    fee = int(min(deposit, int(round(rate * 0.08))))
    return {
        "rate": int(rate), "until": int(until), "release": int(release),
        "deposit": int(deposit), "fee": int(fee)
    }


def _group_offers(obs, day, board):
    inquiries = obs.get("inquiries") or []
    if not isinstance(inquiries, list):
        return []
    by_night = {_integer(x.get("night")): x for x in board}
    free = {n: max(0, _integer(x.get("free"))) for n, x in by_night.items()}
    index = _integer((obs.get("bulletin") or {}).get("index"), 100)
    indicative = []
    candidates = []

    for pos, inquiry in enumerate(inquiries):
        try:
            if not isinstance(inquiry, dict):
                continue
            ident = inquiry.get("id")
            if not isinstance(ident, str) or not ident:
                continue
            if inquiry.get("held") is not None:
                continue
            first = _integer(inquiry.get("first"))
            close = _integer(inquiry.get("close"), -1)
            requested = inquiry.get("rooms") or []
            if not isinstance(requested, list) or not requested or close < day or first <= day:
                continue
            requested = [max(0, _integer(x)) for x in requested]
            if not any(requested):
                continue
            memory = STATE["offers"].get(ident)
            reply = inquiry.get("reply") or {}
            if reply.get("status") == "counter":
                STATE["replies"][ident] = dict(reply)
            elif not reply and ident in STATE["replies"]:
                reply = dict(STATE["replies"][ident])
                reply["remembered"] = True
            status = reply.get("status")
            last_day = min(close, first - 1)
            must_firm = day >= last_day or first - day <= 2
            formal = must_firm or status in ("counter", "firm", "terms") or memory is not None
            terms = _terms(inquiry, memory, day, formal, reply)
            if terms is None or terms["rate"] < 150:
                continue
            base = {
                "id": ident, "firm": bool(formal), "rooms": list(requested),
                "rate": terms["rate"], "until": terms["until"],
                "release": terms["release"], "deposit": terms["deposit"],
                "fee": terms["fee"]
            }
            if not formal:
                indicative.append(base)
                STATE["offers"][ident] = {"offer": dict(base), "day": day}
                continue

            value = 0.0
            possible = True
            if ((index >= 110 and terms["rate"] < 540) or (95 <= index < 110 and terms["rate"] < 480)) and first - day > 2:
                continue
            for i, amount in enumerate(requested):
                n = first + i
                if amount and n not in by_night:
                    possible = False
                    break
                night = by_night.get(n, {})
                sold = max(0, _integer(night.get("sold")))
                # Scarce peak rooms need a higher group rate than shoulder
                # nights.  This score determines priority, not a hard refusal.
                opportunity = 525 if n in PEAK and n - day > 4 else 350
                if n - day <= 2:
                    opportunity -= 85
                value += amount * (terms["rate"] - opportunity)
            if not possible:
                continue
            # High-rate groups get first access to shared capacity; the small
            # position term makes ordering deterministic.
            candidates.append((value / max(1, sum(requested)), value, terms["rate"], -pos, base, inquiry))
        except Exception:
            continue

    candidates.sort(key=lambda x: (x[0], x[1], x[2], x[3]), reverse=True)
    firm_offers = []
    for _value, _total, _rate, _pos, offer, inquiry in candidates:
        first = _integer(inquiry.get("first"))
        requested = offer["rooms"]
        rooms = []
        total_request = sum(requested)
        for i, amount in enumerate(requested):
            n = first + i
            night = by_night[n]
            sold = max(0, _integer(night.get("sold")))
            signed = max(0, _integer(night.get("signed")))
            quoted = max(0, _integer(night.get("quoted")))
            cap = _group_cap(n, day, sold, index)
            if offer["rate"] >= 650:
                cap = min(475, cap + 25)
            quota = max(0, cap - signed - quoted)
            take = min(amount, free.get(n, 0), quota)
            rooms.append(int(max(0, take)))
        if sum(rooms) <= 0:
            continue
        # Very small fragments are unlikely to be useful to a buyer and can
        # strand the project in negotiation.  On the final possible day, take
        # whatever profitable inventory is available instead.
        if sum(rooms) < 0.30 * total_request and day < min(_integer(inquiry.get("close"), day), first - 1):
            continue
        offer["rooms"] = rooms
        firm_offers.append(offer)
        STATE["offers"][offer["id"]] = {"offer": dict(offer), "day": day}
        for i, amount in enumerate(rooms):
            n = first + i
            free[n] = max(0, free.get(n, 0) - amount)
            by_night[n]["quoted"] = _integer(by_night[n].get("quoted")) + amount

    # Formal offers are capacity-checked before indicatives; indicatives do not
    # consume rooms and let all remaining buyers reveal their terms.
    return firm_offers + indicative


def decide(observation):
    """Return one valid Action.  Empty action is the safe fallback."""
    try:
        if not isinstance(observation, dict):
            return {}
        day = _integer(observation.get("round"), 0)
        if day < 1 or day > 24:
            return {}
        if day == 1 or not STATE or day <= _integer(STATE.get("day"), 0):
            _reset()
        receipt = observation.get("receipt") or {}
        picked = receipt.get("pickup") or []
        if isinstance(picked, list) and len(picked) == 10:
            STATE["pickup"] = [max(0, _integer(x)) for x in picked]
        else:
            STATE["pickup"] = [0] * 10

        board = observation.get("board") or []
        if not isinstance(board, list):
            return {}
        # Work on copies: capacity allocation updates quoted inventory locally.
        board = [dict(x) for x in board if isinstance(x, dict)]
        action = {}
        rates = _transient_rates(observation, day, board)
        if rates:
            action["rates"] = rates
        offers = _group_offers(observation, day, board)
        if offers:
            action["offers"] = offers

        STATE["previous"] = {
            str(_integer(x.get("night"))): {
                "free": max(0, _integer(x.get("free"))),
                "lead": _integer(x.get("night")) - day,
                "rate": _integer(x.get("rate"), 648)
            }
            for x in board
        }
        STATE["day"] = day
        return action
    except Exception:
        return {}
