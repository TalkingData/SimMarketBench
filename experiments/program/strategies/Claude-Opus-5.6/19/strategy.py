"""Hotel group negotiation and room retention strategy.

Single-file, Python standard library only. Exposes decide(observation) -> dict.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

# ---------------------------------------------------------------------------
# Static parameters
# ---------------------------------------------------------------------------
CAPACITY = 500
ROOM_COST = 325            # sunk operating-right cost per room-night
RECEPTION_COST = 95        # per occupied room-night
RETAIL_CHANNEL = 0.11      # retail channel fee as a fraction of room revenue
GROUP_SERVICE = 0.02       # group service fee as a fraction of room revenue
START_BALANCE = 2_500_000

# Retail pricing reference and floor/ceiling.  A room-night sold as retail
# contributes rate*(1-0.11)-95 to profit; a group room-night contributes
# rate*0.98-95.  The two channels are close in variable margin at the same
# rate, so choice is mostly about occupancy probability and displacement.
RETAIL_BASE = 648
RETAIL_MIN = 468
RETAIL_MAX = 900
GROUP_MIN = 300

# Expo / high-demand nights: the two expo periods are days 17-18 and 22-23.
EXPO_NIGHTS = {17, 18, 22, 23}
# The handover retail bookings indicate compressed periods as well.
HANDOVER_RETAIL = {15: 80, 16: 80, 17: 120, 18: 100, 19: 60, 20: 50,
                   21: 80, 22: 110, 23: 70, 24: 50}

# Rough expected retail pickup (rooms per night, per day of sales) by type of
# night.  These are used only as a relative pacing benchmark.  The exact
# demand model is unknown, so rates are updated with observed pickup as well.
DEMAND_INDEX = {
    15: 0.70, 16: 0.72, 17: 1.65, 18: 1.55, 19: 0.82,
    20: 0.68, 21: 0.90, 22: 1.70, 23: 1.50, 24: 0.65,
}

# Per-call state.  The evaluator runs each market in its own process, so
# module-level state is safe.
_STATE: Dict[str, Any] = {}


def _state() -> Dict[str, Any]:
    if not _STATE:
        _STATE.update({
            "seen_rounds": set(),
            "pickup_history": {},       # night -> total observed retail pickup
            "last_free": {},            # night -> previous free count
            "rates": {},                # night -> last posted retail rate
            "inquiry_seen": {},         # id -> first seen observation
            "offer_history": {},        # id -> list of offer snapshots
            "signed_history": {},       # id -> signed offer
            "last_round": 0,
        })
    return _STATE


def _as_int(x: Any, default: int = 0) -> int:
    try:
        i = int(x)
        return i if i == x or isinstance(x, (int,)) else default
    except Exception:
        return default


def _safe_round(x: float) -> int:
    return int(math.floor(x + 0.5))


def _clip(x: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, x))


def _night_key(n: int) -> str:
    return str(int(n))


def _is_expo(n: int) -> bool:
    return int(n) in EXPO_NIGHTS


def _retail_margin(rate: int) -> float:
    """Variable contribution of one additional retail room-night."""
    return rate * (1.0 - RETAIL_CHANNEL) - RECEPTION_COST


def _group_margin(rate: int) -> float:
    """Variable contribution of one additional group room-night."""
    return rate * (1.0 - GROUP_SERVICE) - RECEPTION_COST


def _expected_retail_fill(rate: int, night: int, round_no: int,
                            free: int, peers: List[int]) -> float:
    """Heuristic expected retail pickup for a night on a given day.

    This is intentionally simple: it blends a reference market price, the
    two peer prices, the expo premium, and the remaining sales horizon.
    Only relative comparisons matter for pricing decisions.
    """
    if free <= 0:
        return 0.0
    peer_avg = (sum(peers) / len(peers)) if peers else RETAIL_BASE
    # Reference room rate for the night: expo nights clear above base.
    ref = RETAIL_BASE
    if night in (17, 18, 22, 23):
        ref = 760
    elif night in (15, 16, 19, 20, 24):
        ref = 610
    else:
        ref = 650
    # Blend reference and peer average; the market is competitive.
    market_ref = 0.55 * ref + 0.45 * peer_avg
    # Demand falls as price rises above reference.  Exponential elasticity
    # is smooth and avoids extreme values.
    gap = (rate - market_ref) / 180.0
    price_factor = math.exp(-1.35 * gap)
    price_factor = max(0.03, min(8.0, price_factor))

    days_left = max(1, night - round_no + 1)
    # Demand index: high for expo nights, moderate otherwise.
    idx = DEMAND_INDEX.get(night, 0.80)
    # Pickup per day grows a little as the stay approaches, then peaks.
    time_factor = 0.65 + 0.55 * math.exp(-0.5 * ((days_left - 3.0) / 3.5) ** 2)
    # Base expected daily retail pickup across the whole hotel at the
    # reference rate.  It is deliberately modest.
    base_pickup = 8.0 * idx * time_factor
    # Remaining free inventory affects how much of the market we can absorb.
    # If inventory is tight, expected fill is capped by free.
    expected = base_pickup * price_factor
    if expected < 0.0:
        expected = 0.0
    return min(float(free), expected)


def _retail_rate_for(night: int, round_no: int, free: int, sold: int,
                     quoted: int, signed: int, peers: List[int],
                     state: Dict[str, Any]) -> int:
    """Choose a posted retail rate for one night.

    The optimizer uses a marginal revenue heuristic: raise price when
    remaining inventory is plentiful relative to remaining demand, lower
    it when the night is close and still empty.  Expo nights command a
    premium.
    """
    if night < round_no:
        return 0
    # Current availability includes all unsold rooms.
    avail = max(0, CAPACITY - sold - signed)  # free + quoted
    if avail <= 0:
        return RETAIL_BASE

    # Baseline rate by night type and demand index.
    idx = DEMAND_INDEX.get(night, 0.80)
    if night in EXPO_NIGHTS:
        base = 648 + 95 * min(1.0, idx - 0.8)
        # We can push expo rates above rack when vacancy is still high.
        base += 45
    elif idx >= 0.85:
        base = 648 + 10
    elif idx >= 0.72:
        base = 635
    else:
        base = 620

    # Competitive positioning vs the two peers.
    peers = [p for p in (peers or []) if isinstance(p, int) and p > 0]
    peer_avg = sum(peers) / len(peers) if peers else 648.0
    if peer_avg > 0:
        # Stay near the market but do not follow irrational prices.
        anchored = 0.15 * base + 0.85 * _clip(int(peer_avg), 450, 850)
        base = 0.45 * base + 0.55 * anchored

    # Inventory pressure.  Remaining capacity after likely group holds.
    # Use a simple supply/demand ratio: plenty of rooms left => lower price.
    days_left = max(1, night - round_no + 1)
    expected_retail_need = 0.0
    # We cannot forecast the future exactly; use current sold plus handover
    # plus a conservative estimate of future retail pickup.
    sold_pace = sold
    if night in HANDOVER_RETAIL:
        sold_pace = max(sold, HANDOVER_RETAIL[night])
    # if there are many empty rooms near check-in, discount to fill.
    urgency = 0.0
    if days_left <= 1:
        urgency = 1.0
    elif days_left <= 2:
        urgency = 0.55
    elif days_left <= 3:
        urgency = 0.25
    elif days_left <= 5:
        urgency = 0.10

    if avail > 220:
        base -= 35 * urgency + 10
    elif avail > 150:
        base -= 18 * urgency + 5
    elif avail < 60:
        base += 22
    elif avail < 100:
        base += 10

    # Near check-in with very high vacancy: discount more aggressively.
    if days_left <= 1 and avail > 150:
        base -= 55
    elif days_left <= 2 and avail > 180:
        base -= 30

    if night in EXPO_NIGHTS:
        # Expo demand is inelastic, but do not leave rooms empty.  A mild
        # day-after discount only applies to extreme vacancies.
        if days_left <= 1 and avail > 220:
            base -= 25
        elif days_left <= 1 and avail > 160:
            base -= 10
    else:
        # Shoulder/non-expo nights are more price-sensitive.
        if days_left <= 2 and avail > 120:
            base -= 20
        elif days_left <= 2 and avail > 180:
            base -= 35

    # If the board is heavily pre-committed by groups, hold the price.
    committed = sold + signed + quoted
    if committed >= 400:
        base += 15

    # Anchor to last posted rate to avoid daily volatility; but allow
    # necessary cuts as check-in approaches.
    prev = state["rates"].get(night)
    if prev is not None:
        if abs(base - prev) <= 15 and urgency < 0.5:
            base = 0.65 * prev + 0.35 * base
        else:
            base = 0.40 * prev + 0.60 * base

    lo = RETAIL_MIN
    hi = RETAIL_MAX
    if _is_expo(night):
        lo = 560
    rate = _clip(_safe_round(base), lo, hi)
    # Never quote below the marginal reception cost plus a modest margin.
    rate = max(rate, 430)
    return rate


def _choose_deposit_fee(rate: int, n_rooms: int, first: int, release: int,
                        round_no: int, kind: str, state: Dict[str, Any]) -> tuple[int, int]:
    """Choose deposit and retention fee.

    The deposit is only a timing item; the retention fee is real revenue
    when rooms are released at the list-confirmation day.  A high fee can
    discourage over-booking or be rejected by the buyer, so we keep it at a
    moderate fraction of rate.  Training groups are assumed to be more
    price-sensitive and less likely to release rooms; organizers may adjust
    room blocks more.  We use a conservative fee schedule.
    """
    if kind == "organizer":
        fee_frac = 0.16
    elif kind == "exhibitor":
        fee_frac = 0.12
    elif kind == "training":
        fee_frac = 0.08
    else:
        fee_frac = 0.10
    # Encourage a commitment but avoid discouraging signing.
    fee = int(round(rate * fee_frac))
    fee = _clip(fee, 0, rate)
    # Deposit should generally equal the full stay value per room-night; the
    # buyer pays it at signing and it is credited later.  Setting deposit
    # near the rate is standard.  A lower deposit may make the offer less
    # credible.  We use full rate, constrained by validation.
    deposit = max(fee, rate)
    deposit = min(deposit, rate)
    return deposit, fee


def _group_rate_decision(inq: Dict[str, Any], round_no: int,
                         state: Dict[str, Any], board_by_night: Dict[int, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Return an Offer dict for an inquiry, or None to wait/skip."""
    try:
        iid = str(inq.get("id"))
        first = int(inq.get("first", 0))
        close = int(inq.get("close", 0))
        opened = int(inq.get("opened", 1))
        target = int(inq.get("target", 0))
        rooms = list(inq.get("rooms") or [])
    except Exception:
        return None
    if not iid or not rooms or first <= 0:
        return None
    n_nights = len(rooms)
    nights = [first + i for i in range(n_nights)]
    # We can only act on nights at or after today; release must precede first.
    if first <= round_no:
        return None
    # Validity: until at least today and >= opened, <= close, and release
    # before first check-in.
    until = min(close, first - 1)
    if until < round_no or until < opened:
        return None
    release = first - 1
    if release >= first:
        release = first - 1
    if release < until or release < round_no:
        return None
    # A valid formal offer already held: do not submit another while active.
    held = inq.get("held")
    if held:
        return None

    # Rooms requested by the group.  We may trim if our available inventory
    # is tight.  Never exceed inquiry rooms; at least one room overall.
    req = [_as_int(r, 0) for r in rooms]
    if not any(r > 0 for r in req):
        return None

    # Determine intended quantities.  For large groups, cap per night based
    # on remaining inventory and projected retail demand.
    qty: List[int] = []
    for i, n in enumerate(nights):
        r = max(0, req[i])
        if r == 0 or n < round_no:
            qty.append(0)
            continue
        b = board_by_night.get(n, {})
        free = _as_int(b.get("free", 0))
        quoted = _as_int(b.get("quoted", 0))
        signed = _as_int(b.get("signed", 0))
        sold = _as_int(b.get("sold", 0))
        # We can use free rooms only; formal offer will hold against free.
        # Keep a small retail buffer, but group bookings are valuable.
        avail_for_group = max(0, free)
        # Reserve a retail buffer only when the night is far out and expo
        # demand is expected to be strong; otherwise group business is good.
        buffer = 12 if n in EXPO_NIGHTS else 6
        if n - round_no <= 2:
            buffer = 4
        max_take = max(0, avail_for_group - buffer)
        # Also do not commit more than expected remaining retail demand if
        # inventory is huge; but groups have a 2% fee vs 11% retail fee and
        # are therefore slightly more margin-efficient at equal rates.
        take = min(r, max_take)
        qty.append(take)

    if not any(q > 0 for q in qty):
        return None

    # Pricing strategy: aim to win at or slightly below target.  The target
    # is the buyer's expected price; a modest concession increases acceptance
    # probability.  Expo nights deserve a premium, and we can test the target.
    kind = str(inq.get("kind", ""))
    expo_count = sum(1 for n in nights if n in EXPO_NIGHTS)
    avg_demand = sum(DEMAND_INDEX.get(n, 0.8) for n in nights) / max(1, n_nights)
    bid = target
    # Training teams are price-sensitive; organizers and exhibitors have
    # higher willingness to pay for guaranteed blocks.
    if kind == "training":
        bid = int(round(target * 0.99))
    elif kind == "organizer":
        bid = int(round(target * 1.00))
    elif kind == "exhibitor":
        bid = int(round(target * 1.00))
    else:
        bid = target

    # If demand is high (exp) push toward the upper end, but never above a
    # rational ceiling versus our retail rate.  At target-close, acceptance
    # matters more than squeezing a few yuan.
    if expo_count > 0 and expo_count >= max(1, n_nights // 2):
        bid = int(round(bid * 1.00))

    # Do not bid below marginal cost; also keep a premium over group floor.
    bid = max(bid, GROUP_MIN)
    # Relative to retail: a group room has lower channel fee, so we can bid
    # up to roughly the retail rate and still be better off.  But buyers
    # compare with other hotels, so remain near target.
    max_bid = RETAIL_MAX
    # If target is absurdly high, cap at a sensible level near expo rack.
    bid = _clip(bid, GROUP_MIN, max_bid)

    # If we have only partial quantities (supply-constrained), raise rate a
    # bit: we are allocating scarce rooms to the most profitable buyer.
    if sum(qty) < sum(min(x, req[i]) for i, x in enumerate(qty)):
        pass
    total_req = sum(req)
    total_qty = sum(qty)
    if total_qty < total_req:
        bid = int(round(bid * 1.00))
        bid = _clip(bid, GROUP_MIN, max_bid)

    deposit, fee = _choose_deposit_fee(bid, total_qty, first, release,
                                       round_no, kind, state)
    # Basic final validation guarantees.
    if not (0 <= fee <= deposit <= bid):
        return None
    if not (opened <= until <= close and until <= release < first):
        return None
    if len(qty) != n_nights or not any(q > 0 for q in qty):
        return None

    return {
        "id": iid,
        "firm": True,
        "rooms": qty,
        "rate": int(bid),
        "until": int(until),
        "release": int(release),
        "deposit": int(deposit),
        "fee": int(fee),
    }


def _maybe_intent(inq: Dict[str, Any], round_no: int) -> Optional[Dict[str, Any]]:
    """Send an indication of interest when it is useful.

    Intent does not hold rooms and cannot be signed.  It is useful mainly to
    start supplier review early and to signal interest.  Since every project
    has only one supplier review, a low-priced intent can be sent to learn
    the buyer's reaction, but formal offers are the revenue path.  We send a
    soft indication only when the inquiry is new and has no reply, and when
    its first stay is still comfortably ahead.
    """
    if inq.get("held") or inq.get("reply"):
        return None
    try:
        iid = str(inq.get("id"))
        first = int(inq.get("first", 0))
        close = int(inq.get("close", 0))
        opened = int(inq.get("opened", 1))
        target = int(inq.get("target", 0))
        rooms = list(inq.get("rooms") or [])
    except Exception:
        return None
    if not iid or not rooms or first <= round_no:
        return None
    until = min(close, first - 1)
    if until < round_no or until < opened:
        return None
    release = first - 1
    if release >= first:
        release = first - 1
    if release < until or release < round_no:
        return None
    req = [_as_int(r, 0) for r in rooms]
    if not any(r > 0 for r in req):
        return None
    # Intent price slightly below target; this is non-binding and reveals
    # whether the buyer is responsive.
    bid = max(GROUP_MIN, int(round(target * 0.97)))
    deposit, fee = _choose_deposit_fee(bid, sum(req), first, release,
                                       round_no, str(inq.get("kind", "")), _state())
    return {
        "id": iid,
        "firm": False,
        "rooms": req,
        "rate": int(bid),
        "until": int(until),
        "release": int(release),
        "deposit": int(deposit),
        "fee": int(fee),
    }


def _handle_reply(inq: Dict[str, Any], round_no: int,
                  board_by_night: Dict[int, Dict[str, Any]],
                  state: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """React to a buyer reply by submitting a suitable offer."""
    reply = inq.get("reply") or {}
    status = str(reply.get("status", ""))
    held = inq.get("held")
    if held:
        # A live formal quote already exists.  We cannot replace it, but can
        # continue negotiating in principle.  Submitting another scheme is
        # not effective until the held quote ends, so simply wait.
        return None
    if status == "firm":
        # Buyer wants a formal quote.  Use our standard decision.
        return _group_rate_decision(inq, round_no, state, board_by_night)
    if status == "counter":
        # Buyer proposes concrete rate/deposit/list_day.  We may accept the
        # counter if it is profitable, or improve slightly to close.
        try:
            cr = int(reply.get("rate", 0))
            cd = int(reply.get("deposit", 0))
            list_day = int(reply.get("list_day", 0))
            first = int(inq.get("first", 0))
            close = int(inq.get("close", 0))
            opened = int(inq.get("opened", 1))
            rooms = list(inq.get("rooms") or [])
        except Exception:
            return _group_rate_decision(inq, round_no, state, board_by_night)
        if cr <= 0 or first <= round_no:
            return _group_rate_decision(inq, round_no, state, board_by_night)
        # The counter rate must leave an acceptable contribution.  If it is
        # above our floor, accept it; otherwise make a modest counter-offer
        # near target.
        if cr >= GROUP_MIN and cr >= 330:
            req = [_as_int(r, 0) for r in rooms]
            if not any(req):
                return None
            # Quantity: honor current free inventory with a small buffer.
            qty = []
            for i, n in enumerate(range(first, first + len(req))):
                if n < round_no:
                    qty.append(0)
                    continue
                b = board_by_night.get(n, {})
                free = _as_int(b.get("free", 0))
                take = min(req[i], max(0, free - (8 if n in EXPO_NIGHTS else 4)))
                qty.append(take)
            if not any(qty):
                return _group_rate_decision(inq, round_no, state, board_by_night)
            # Validity through the buyer's proposed list day or close.
            until = min(close, first - 1)
            if until < round_no:
                return None
            if list_day and round_no <= list_day < first:
                # Use list_day as release, and validity at least until
                # min(close, list_day).  The buyer mentions list_day; using
                # it as our release signals acceptance.  If it is before
                # today, fall back to close.
                release = max(round_no, list_day)
                until = min(until, release)
            else:
                release = first - 1
                if release >= first:
                    release = first - 1
            if release >= first or until < round_no:
                return _group_rate_decision(inq, round_no, state, board_by_night)
            deposit = min(cr, max(cd, 0))
            if deposit <= 0:
                deposit = cr
            deposit = _clip(deposit, 0, cr)
            # Retention fee based on group type and rate.
            _, fee = _choose_deposit_fee(cr, sum(qty), first, release,
                                         round_no, str(inq.get("kind", "")), state)
            if fee > deposit:
                fee = deposit
            return {
                "id": str(inq.get("id")),
                "firm": True,
                "rooms": qty,
                "rate": int(cr),
                "until": int(until),
                "release": int(release),
                "deposit": int(deposit),
                "fee": int(fee),
            }
        # Counter too low: return to standard decision (which may quote a
        # higher rate) if we can still do so.
        return _group_rate_decision(inq, round_no, state, board_by_night)
    if status == "terms":
        # Buyer wants to renegotiate terms.  Try a formal offer anchored to
        # target, or a slightly improved one if we previously held and got
        # revised.
        return _group_rate_decision(inq, round_no, state, board_by_night)
    # Unknown / informational reply: do not spam; wait.
    return None


def _update_memory(observation: Dict[str, Any], state: Dict[str, Any]) -> None:
    """Consume previous-night receipt and board changes."""
    round_no = _as_int(observation.get("round", 0))
    board = observation.get("board") or []
    receipt = observation.get("receipt") or {}
    # Track pickup by comparing cumulative sold/free isn't reliable because
    # groups can change; but receipt.pickup is exact for retail.
    pickup = receipt.get("pickup") if isinstance(receipt, dict) else None
    if isinstance(pickup, list):
        for i, v in enumerate(pickup[:10]):
            n = 15 + i
            state["pickup_history"][n] = state["pickup_history"].get(n, 0) + _as_int(v, 0)
    # Record signed offers from receipt events for potential future learning.
    if isinstance(receipt, dict):
        for ev in receipt.get("actions") or []:
            try:
                if ev.get("status") == "signed" and isinstance(ev.get("offer"), dict):
                    state["signed_history"][str(ev.get("id"))] = ev["offer"]
            except Exception:
                pass
    # Store current rates from board (latest published).
    for b in board:
        try:
            n = int(b.get("night", 0))
            r = int(b.get("rate", 0))
            if n >= 15:
                if n not in state["rates"] and r > 0:
                    state["rates"][n] = r
        except Exception:
            pass
    state["last_round"] = max(state.get("last_round", 0), round_no)


def decide(observation: Dict[str, Any]) -> Dict[str, Any]:
    """Main entry point.  Returns a JSON-serializable action dict."""
    state = _state()
    try:
        obs = observation if isinstance(observation, dict) else {}
        _update_memory(obs, state)
        round_no = _as_int(obs.get("round", 1), 1)
        rounds = _as_int(obs.get("rounds", 24), 24)
        board = list(obs.get("board") or [])
        board_by_night: Dict[int, Dict[str, Any]] = {}
        for b in board:
            try:
                board_by_night[int(b.get("night"))] = b
            except Exception:
                pass

        action: Dict[str, Any] = {}

        # ------------------------------------------------------------------
        # Retail posted rates for all still-operable nights.
        # ------------------------------------------------------------------
        rates: Dict[str, int] = {}
        for n in range(15, 25):
            if n < round_no:
                continue
            b = board_by_night.get(n)
            if not b:
                continue
            free = _as_int(b.get("free", 0))
            quoted = _as_int(b.get("quoted", 0))
            signed = _as_int(b.get("signed", 0))
            sold = _as_int(b.get("sold", 0))
            peers = [p for p in (b.get("peers") or []) if isinstance(p, (int,))]
            # Use available inventory (free + quoted) as the pressure signal.
            avail = max(0, free + quoted)
            rate = _retail_rate_for(n, round_no, avail, sold, quoted, signed,
                                    peers, state)
            rates[_night_key(n)] = int(rate)
        if rates:
            action["rates"] = rates

        # ------------------------------------------------------------------
        # Group inquiries / replies.
        # ------------------------------------------------------------------
        offers: List[Dict[str, Any]] = []
        seen_ids = set()
        inquiries = list(obs.get("inquiries") or [])
        # Priority: reply/counter handling first, then new inquiries.  All
        # offers in one action are processed in order, so an early hold can
        # consume inventory and later offers may fail.  To avoid wasting
        # orders, sort by expected value (expo nights and high rate first).
        candidates: List[tuple] = []
        for inq in inquiries:
            try:
                iid = str(inq.get("id"))
                if not iid or iid in seen_ids:
                    continue
                seen_ids.add(iid)
                reply = inq.get("reply")
                held = inq.get("held")
                first = int(inq.get("first", 0))
                close = int(inq.get("close", 0))
                # Skip inquiries whose stay has already started or whose
                # deadline has passed with no action possible.
                if first <= round_no:
                    continue
                if close < round_no:
                    continue
                priority = 0.0
                if reply and not held:
                    st = str(reply.get("status", ""))
                    if st in ("firm", "counter", "terms"):
                        priority += 100.0
                target = _as_int(inq.get("target", 0))
                priority += min(100.0, target / 10.0)
                if first in EXPO_NIGHTS:
                    priority += 20.0
                candidates.append((priority, inq))
            except Exception:
                continue
        candidates.sort(key=lambda x: x[0], reverse=True)

        for _, inq in candidates:
            try:
                iid = str(inq.get("id"))
                held = inq.get("held")
                reply = inq.get("reply")
                offer = None
                if held:
                    # Existing formal offer is still valid: do not submit
                    # another while it is binding.
                    offer = None
                elif reply:
                    offer = _handle_reply(inq, round_no, board_by_night, state)
                else:
                    # Fresh inquiry.  We usually send a firm offer directly
                    # if the stay is not too far out; intent is useful only
                    # for supplier review when there is ample time.  For
                    # simplicity and revenue, send firm directly except
                    # very early large projects.
                    first = _as_int(inq.get("first", 0))
                    if False and _as_int(inq.get("target", 0)) >= 500:
                        # Try a non-binding interest first for high-value
                        # projects with long lead time.  If the buyer has
                        # already been reviewed, skip straight to firm.
                        offer = _maybe_intent(inq, round_no)
                    else:
                        offer = _group_rate_decision(inq, round_no, state, board_by_night)
                if offer is not None:
                    # Final sanitization / validation against inquiry.
                    try:
                        rid = str(offer.get("id"))
                        if rid != iid:
                            continue
                        rooms = list(offer.get("rooms") or [])
                        reqs = list(inq.get("rooms") or [])
                        if len(rooms) != len(reqs) or len(rooms) == 0:
                            continue
                        if any(_as_int(rooms[i], 0) > _as_int(reqs[i], 0) for i in range(len(rooms))):
                            continue
                        if not any(_as_int(x, 0) > 0 for x in rooms):
                            continue
                        rate = _as_int(offer.get("rate", 0))
                        until = _as_int(offer.get("until", 0))
                        release = _as_int(offer.get("release", 0))
                        deposit = _as_int(offer.get("deposit", 0))
                        fee = _as_int(offer.get("fee", 0))
                        first = _as_int(inq.get("first", 0))
                        close = _as_int(inq.get("close", 0))
                        opened = _as_int(inq.get("opened", 1))
                        if not (rate > 0 and 0 <= fee <= deposit <= rate):
                            continue
                        if not (opened <= until <= close and until <= release < first):
                            continue
                        if until < round_no or release < round_no:
                            continue
                        offers.append(offer)
                    except Exception:
                        continue
            except Exception:
                continue

        if offers:
            action["offers"] = offers
        # The Action schema allows only rates and offers; empty dict is valid.
        return action
    except Exception:
        # Never crash the market run: an empty action is valid.
        try:
            return {}
        except Exception:
            return {}
