"""Hotel group-negotiation and transient-pricing strategy.

This module uses only the Python standard library.  A single Strategy object
keeps the per-market memory across the 24 daily calls.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple


NIGHTS: Tuple[int, ...] = tuple(range(15, 25))
PEAK_NIGHTS = frozenset((17, 18, 22, 23))
INITIAL_SOLD: Dict[int, int] = {
    15: 80, 16: 80, 17: 120, 18: 100, 19: 60,
    20: 50, 21: 80, 22: 110, 23: 70, 24: 50,
}


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except Exception:
        return default


def _clamp(value: float, low: float, high: float) -> float:
    if value < low:
        return low
    if value > high:
        return high
    return value


class Strategy:
    # Room demand at the peer-average price is modelled as
    #   daily_demand[night] * (own_rate / peer_avg) ** (-ELASTICITY)
    # per selling day.  The estimate of daily_demand is updated from receipts.
    ELASTICITY = 1.5
    VARIABLE_COST_AT_ELASTICITY = (ELASTICITY / (ELASTICITY - 1.0)) * (95.0 / 0.89)

    def __init__(self) -> None:
        self.current_round = 0
        self.last_round = 0
        self.bulletin_index = 100.0
        self.last_bulletin_factor = 1.0
        self.last_receipt_day = 0
        self.pickup_observations = 0

        # Estimated transient demand per day at the peer-average rate.
        self.daily_demand: Dict[int, float] = {
            n: max(4.0, 0.11 * INITIAL_SOLD[n]) for n in NIGHTS
        }

        self.last_effective_rates: Dict[int, int] = {}
        self.last_peers: Dict[int, float] = {}

        # Group-negotiation memory.
        self.offers: Dict[str, Dict[str, Any]] = {}
        self.signed_ids: set[str] = set()
        self.dead_ids: set[str] = set()
        self.revised_ids: set[str] = set()

        # Buyer terms.  Deposit is mostly a cash-timing/commitment device;
        # the retention fee becomes revenue only for rooms released at list.
        self.deposit_ratio = 0.20
        self.fee_ratio = 0.10

    # ------------------------------------------------------------------
    # Observation parsing and learning
    # ------------------------------------------------------------------
    def _parse_board(self, obs: Dict[str, Any]) -> Dict[int, Dict[str, Any]]:
        board: Dict[int, Dict[str, Any]] = {}
        for raw in obs.get('board') or []:
            if not isinstance(raw, dict):
                continue
            try:
                night = int(raw.get('night'))
            except Exception:
                continue
            peers: List[int] = []
            for value in (raw.get('peers') or [])[:2]:
                try:
                    peers.append(max(1, int(value)))
                except Exception:
                    peers.append(648)
            board[night] = {
                'free': max(0, _as_int(raw.get('free'), 0)),
                'quoted': max(0, _as_int(raw.get('quoted'), 0)),
                'signed': max(0, _as_int(raw.get('signed'), 0)),
                'sold': max(0, _as_int(raw.get('sold'), 0)),
                'rate': max(1, _as_int(raw.get('rate'), 648)),
                'peers': peers,
            }
        return board

    def _peer_average(self, info: Optional[Dict[str, Any]], fallback: int) -> float:
        if info:
            peers = info.get('peers') or []
            if peers:
                return max(1.0, sum(peers) / float(len(peers)))
        return float(max(1, fallback))

    def _update_demand_from_receipt(self, receipt: Dict[str, Any]) -> None:
        pickup = receipt.get('pickup')
        if not isinstance(pickup, list) or len(pickup) != 10:
            return

        bf = _clamp(self.last_bulletin_factor, 0.70, 1.40)
        for i, n in enumerate(NIGHTS):
            # Once the night has passed, further demand observations are not
            # useful for future pricing.
            if n < self.current_round:
                continue
            q = max(0, _as_int(pickup[i], 0))
            rate = max(1, _as_int(self.last_effective_rates.get(n), 648))
            peer = max(1.0, _as_float(self.last_peers.get(n), 648.0))
            relative = _clamp(float(rate) / peer, 0.25, 4.0)
            price_effect = relative ** (-self.ELASTICITY)
            observed_at_peer = q / max(0.03, bf * price_effect)
            old = self.daily_demand.get(n, 7.0)
            # First few days move faster; later observations are blended more
            # gently because the true daily demand varies by weekday/event.
            weight = 0.26 if self.pickup_observations < 3 else 0.13
            updated = old * (1.0 - weight) + observed_at_peer * weight
            self.daily_demand[n] = _clamp(updated, 0.25, 120.0)

        self.pickup_observations += 1

    def _process_receipt(self, obs: Dict[str, Any]) -> None:
        receipt = obs.get('receipt') or {}
        if not isinstance(receipt, dict) or not receipt:
            return
        day = _as_int(receipt.get('day'), self.last_round)
        if day <= self.last_receipt_day:
            return

        self._update_demand_from_receipt(receipt)

        for event in receipt.get('actions') or []:
            if not isinstance(event, dict):
                continue
            iid = str(event.get('id', ''))
            if not iid:
                continue
            status = str(event.get('status', ''))
            if status == 'signed':
                self.signed_ids.add(iid)
            elif status in ('elsewhere', 'expired'):
                self.dead_ids.add(iid)
            elif status == 'revise':
                self.revised_ids.add(iid)
            elif status == 'confirmed':
                previous = self.offers.get(iid) or {}
                offered = previous.get('rooms') or []
                confirmed = event.get('rooms') or []
                if isinstance(offered, list) and isinstance(confirmed, list):
                    off_total = sum(max(0, _as_int(x, 0)) for x in offered)
                    con_total = sum(max(0, _as_int(x, 0)) for x in confirmed)
                    if off_total > 0:
                        reduction = _clamp(1.0 - float(con_total) / float(off_total), 0.0, 1.0)
                        # If groups routinely release rooms late, protect the
                        # inventory with somewhat larger deposit/retention terms.
                        self.deposit_ratio = _clamp(
                            self.deposit_ratio + 0.025 * (reduction - 0.10),
                            0.10, 0.40,
                        )
                        self.fee_ratio = _clamp(
                            self.fee_ratio + 0.035 * (reduction - 0.05),
                            0.04, 0.30,
                        )

        self.last_receipt_day = day

    def _learn(self, obs: Dict[str, Any]) -> None:
        previous = self.current_round
        self.last_round = previous
        self.current_round = max(1, _as_int(obs.get('round'), previous + 1))

        # Yesterday's pickup was generated under yesterday's bulletin factor.
        self._process_receipt(obs)

        bulletin = obs.get('bulletin') or {}
        if isinstance(bulletin, dict):
            self.bulletin_index = _clamp(
                _as_float(bulletin.get('index'), 100.0), 50.0, 170.0
            )
        self.last_bulletin_factor = _clamp(self.bulletin_index / 100.0, 0.75, 1.35)

    # ------------------------------------------------------------------
    # Transient demand / rack-rate pricing
    # ------------------------------------------------------------------
    def _selling_days(self, night: int) -> int:
        return max(1, night - self.current_round + 1)

    def _expected_transient(self, night: int, rate: float, peer: float) -> float:
        peer = max(1.0, peer)
        relative = _clamp(float(rate) / peer, 0.25, 4.0)
        price_effect = relative ** (-self.ELASTICITY)
        bf = _clamp(self.last_bulletin_factor, 0.70, 1.40)
        return self.daily_demand.get(night, 7.0) * self._selling_days(night) * bf * price_effect

    def _choose_rack_rates(self, board: Dict[int, Dict[str, Any]],
                           projected_free: Dict[int, int]) -> Dict[str, int]:
        out: Dict[str, int] = {}

        for n in NIGHTS:
            if n < self.current_round:
                continue
            info = board.get(n)
            if not info:
                continue
            current_rate = max(1, int(info.get('rate', 648)))
            free = max(0, _as_int(projected_free.get(n, info.get('free', 0))))
            if free <= 0:
                continue

            peer = self._peer_average(info, current_rate)
            days_left = self._selling_days(n)

            # With no observed pickup yet, do not discount blindly.  Only move
            # when the published peer set is materially different from our rack.
            if self.pickup_observations == 0:
                if current_rate > peer * 1.12:
                    desired = peer * 1.08
                elif current_rate < peer * 0.88:
                    desired = peer * 0.95
                else:
                    continue
            else:
                # Fraction of remaining transient inventory we would like to
                # sell over the remaining selling days.  Early in the window
                # we deliberately leave room for group blocks; as arrival gets
                # closer the target rises toward full transient clearance.
                elapsed = 0.0
                if n > 1:
                    elapsed = (self.current_round - 1) / float(n - 1)
                elapsed = _clamp(elapsed, 0.0, 1.0)
                target_fraction = 0.58 + 0.34 * elapsed
                if n in PEAK_NIGHTS:
                    target_fraction += 0.03
                target_fraction = _clamp(target_fraction, 0.52, 0.95)
                target_sales = max(1.0, free * target_fraction)

                expected_at_peer = (
                    self.daily_demand.get(n, 7.0)
                    * days_left
                    * _clamp(self.last_bulletin_factor, 0.70, 1.40)
                )
                if expected_at_peer <= 0.05:
                    desired = self.VARIABLE_COST_AT_ELASTICITY
                else:
                    # Price that would clear the target quantity, floored by
                    # the contribution-maximising price for unconstrained demand.
                    ratio = expected_at_peer / target_sales
                    clearing_price = peer * (max(0.005, ratio) ** (1.0 / self.ELASTICITY))
                    desired = max(self.VARIABLE_COST_AT_ELASTICITY, clearing_price)

                if free < 40:
                    desired *= 1.04

            peak = n in PEAK_NIGHTS
            low_guard = max(160.0, peer * (0.42 if peak else 0.36))
            high_guard = peer * (1.35 if peak else 1.12)
            if days_left <= 1:
                low_guard = max(120.0, peer * 0.28)
                high_guard = max(high_guard, peer * 1.15)
            desired = _clamp(desired, low_guard, max(low_guard, high_guard))

            if desired < current_rate:
                if days_left >= 8:
                    max_move = 0.050
                elif days_left >= 4:
                    max_move = 0.070
                elif days_left >= 2:
                    max_move = 0.110
                elif days_left == 1:
                    max_move = 0.280
                else:
                    max_move = 0.180
                new_rate = max(desired, current_rate * (1.0 - max_move))
            elif desired > current_rate:
                if days_left >= 8:
                    max_move = 0.040
                elif days_left >= 4:
                    max_move = 0.060
                elif days_left >= 2:
                    max_move = 0.080
                else:
                    max_move = 0.100
                new_rate = min(desired, current_rate * (1.0 + max_move))
            else:
                continue

            new_int = max(1, min(9007199254740991, int(round(new_rate))))
            if abs(new_int - current_rate) >= 2:
                out[str(n)] = new_int

        return out

    # ------------------------------------------------------------------
    # Group offers
    # ------------------------------------------------------------------
    def _mode_for(self, inq: Dict[str, Any]) -> Optional[str]:
        iid = str(inq.get('id', ''))
        if not iid:
            return None
        if iid in self.dead_ids or iid in self.signed_ids:
            return None
        if inq.get('held') is not None:
            # A live formal quote already reserves rooms and cannot be changed.
            return None
        close = _as_int(inq.get('close'), 24)
        first = _as_int(inq.get('first'), 15)
        opened = _as_int(inq.get('opened'), 1)
        if opened > self.current_round:
            return None
        if close < self.current_round or first <= self.current_round:
            return None
        return 'formal'

    def _offer_dates(self, inq: Dict[str, Any]) -> Optional[Tuple[int, int]]:
        first = _as_int(inq.get('first'), 15)
        close = _as_int(inq.get('close'), 24)
        current = self.current_round
        max_until = min(close, first - 1)
        if max_until < current:
            return None

        reply = inq.get('reply')
        is_counter = isinstance(reply, dict) and reply.get('status') == 'counter'
        if is_counter:
            review_by = _as_int(reply.get('review_by'), current)
            until = min(max_until, max(current, review_by))
            list_day = _as_int(reply.get('list_day'), first - 1)
            release = min(first - 1, max(until, list_day))
        else:
            # Give the buyer one full extra day to obtain internal approval;
            # still cap the validity by the project close and first arrival.
            until = min(max_until, current + 1)
            release = min(first - 1, max(until, first - 3))

        if release < until:
            release = until
        if until > max_until or release >= first or until < current:
            return None
        return int(until), int(release)

    def _offer_rate(self, inq: Dict[str, Any]) -> int:
        iid = str(inq.get('id', ''))
        target = max(1, _as_int(inq.get('target'), 500))
        previous = self.offers.get(iid) or {}
        previous_rate = max(1, _as_int(previous.get('rate'), target))
        reply = inq.get('reply')
        rate = previous_rate if previous else target

        if isinstance(reply, dict):
            status = reply.get('status')
            if status == 'counter':
                rate = max(1, _as_int(reply.get('rate'), target))
            elif status == 'terms':
                base = previous_rate if previous else target
                rate = int(round(base * 0.97))
            elif status == 'firm':
                rate = previous_rate if previous else target
        elif iid in self.revised_ids and previous:
            rate = int(round(previous_rate * 0.97))

        # Even a modest group rate makes a positive contribution because the
        # operating-right cost is already sunk.
        rate = max(120, rate)
        return int(min(rate, 9007199254740991))

    def _offer_terms(self, inq: Dict[str, Any], rate: int, concession: bool) -> Tuple[int, int]:
        reply = inq.get('reply')
        dep_ratio = self.deposit_ratio
        fee_ratio = self.fee_ratio

        if isinstance(reply, dict) and reply.get('status') == 'counter':
            deposit = max(0, _as_int(reply.get('deposit'), 0))
            deposit = min(deposit, rate)
            fee = min(deposit, max(0, int(round(rate * fee_ratio))))
            return int(deposit), int(fee)

        if concession or (isinstance(reply, dict) and reply.get('status') == 'terms'):
            previous = self.offers.get(str(inq.get('id', ''))) or {}
            prev_rate = max(1, _as_int(previous.get('rate'), rate))
            prev_dep = max(0, _as_int(previous.get('deposit'), 0))
            prev_fee = max(0, _as_int(previous.get('fee'), 0))
            if previous:
                dep_ratio = min(dep_ratio, 0.65 * prev_dep / float(prev_rate), 0.14)
                fee_ratio = min(fee_ratio, 0.65 * prev_fee / float(prev_rate), dep_ratio * 0.65)
            else:
                dep_ratio = min(dep_ratio, 0.14)
                fee_ratio = min(fee_ratio, 0.07)

        deposit = int(round(rate * dep_ratio))
        fee = int(round(rate * fee_ratio))
        deposit = max(0, min(deposit, rate))
        fee = max(0, min(fee, deposit))
        return int(deposit), int(fee)

    def _offer_capacity(self, inq: Dict[str, Any], rate: int,
                        projected_free: Dict[int, int],
                        board: Dict[int, Dict[str, Any]]) -> Optional[List[int]]:
        first = _as_int(inq.get('first'), 15)
        requested = [max(0, _as_int(x, 0)) for x in (inq.get('rooms') or [])]
        if not requested:
            return None

        group_net = 0.98 * float(rate) - 95.0
        if group_net <= 0.0:
            return None

        result: List[int] = []
        for j, req in enumerate(requested):
            night = first + j
            avail = max(0, _as_int(projected_free.get(night), 0))
            if req <= 0 or avail <= 0:
                result.append(0)
                continue

            info = board.get(night)
            current_rate = float(info.get('rate', 648)) if info else 648.0
            peer = self._peer_average(info, int(current_rate))
            expected_transient = self._expected_transient(night, current_rate, peer)
            expected_transient = min(float(avail), expected_transient)
            excess = max(0.0, float(avail) - expected_transient)
            base_capacity = min(float(req), float(avail), excess)

            transient_net = 0.89 * current_rate - 95.0
            # Probability-like share of available rooms expected to be sold
            # to transient guests.  Holding inventory only has an expected
            # opportunity cost in proportion to this pressure; rooms beyond
            # expected transient absorption should be committed to a group
            # whenever the group contribution is positive.
            pressure = min(1.0, max(0.0, float(expected_transient) / max(1.0, float(avail))))
            marginal_transient_net = max(0.0, transient_net) * pressure
            if transient_net <= 0.0 or group_net >= 0.70 * marginal_transient_net:
                alloc = min(req, avail)
            else:
                # Use only rooms that are not expected to be absorbed by
                # transient demand when the group rate is materially lower.
                alloc = int(base_capacity + 1e-9)

            result.append(max(0, min(int(alloc), int(avail), int(req))))

        return result if any(x > 0 for x in result) else None

    def _priority(self, inq: Dict[str, Any], rate: int) -> float:
        total_rooms = sum(max(0, _as_int(x, 0)) for x in (inq.get('rooms') or []))
        group_net = max(1.0, 0.98 * float(rate) - 95.0)
        value = group_net * 10000.0 + min(5000.0, float(total_rooms))
        close = _as_int(inq.get('close'), 24)
        if close <= self.current_round + 1:
            value += 1000.0
        return value

    # ------------------------------------------------------------------
    # Main entry point
    # ------------------------------------------------------------------
    def decide(self, obs: Dict[str, Any]) -> Dict[str, Any]:
        try:
            if not isinstance(obs, dict):
                return {}
            incoming_round = _as_int(obs.get('round'), 0)
            if incoming_round == 1 and self.current_round > 1:
                self.__init__()
            self._learn(obs)
            board = self._parse_board(obs)

            projected_free: Dict[int, int] = {
                n: max(0, _as_int((board.get(n) or {}).get('free'), 0))
                for n in NIGHTS
            }

            candidates: List[Dict[str, Any]] = []
            seen_ids: set[str] = set()
            for inq in obs.get('inquiries') or []:
                if not isinstance(inq, dict):
                    continue
                iid = str(inq.get('id', ''))
                if not iid or iid in seen_ids:
                    continue
                seen_ids.add(iid)
                mode = self._mode_for(inq)
                if mode is None:
                    continue
                dates = self._offer_dates(inq)
                if dates is None:
                    continue
                rate = self._offer_rate(inq)
                candidates.append({
                    'inq': inq,
                    'rate': rate,
                    'until': dates[0],
                    'release': dates[1],
                    'priority': self._priority(inq, rate),
                })

            candidates.sort(key=lambda c: c['priority'], reverse=True)

            offers: List[Dict[str, Any]] = []
            used_revision_ids: set[str] = set()
            for candidate in candidates:
                inq = candidate['inq']
                rate = int(candidate['rate'])
                rooms = self._offer_capacity(inq, rate, projected_free, board)
                if rooms is None:
                    continue

                iid = str(inq.get('id', ''))
                concession = iid in self.revised_ids
                deposit, fee = self._offer_terms(inq, rate, concession)
                offer = {
                    'id': iid,
                    'firm': True,
                    'rooms': [int(x) for x in rooms],
                    'rate': int(rate),
                    'until': int(candidate['until']),
                    'release': int(candidate['release']),
                    'deposit': int(deposit),
                    'fee': int(fee),
                }
                offers.append(offer)
                if concession:
                    used_revision_ids.add(iid)

                first = _as_int(inq.get('first'), 15)
                for j, qty in enumerate(rooms):
                    night = first + j
                    projected_free[night] = max(0, projected_free.get(night, 0) - int(qty))

            action: Dict[str, Any] = {}
            rates = self._choose_rack_rates(board, projected_free)
            if rates:
                action['rates'] = rates
            if offers:
                action['offers'] = offers

            # Save the rates that will be in force today so tomorrow's pickup
            # can be interpreted relative to the correct price and peer set.
            effective: Dict[int, int] = {}
            peer_map: Dict[int, float] = {}
            for n in NIGHTS:
                if n < self.current_round:
                    continue
                info = board.get(n)
                base_rate = max(1, _as_int((info or {}).get('rate'), 648))
                if str(n) in rates:
                    base_rate = max(1, _as_int(rates[str(n)], base_rate))
                effective[n] = base_rate
                peer_map[n] = self._peer_average(info, base_rate)
            self.last_effective_rates = effective
            self.last_peers = peer_map

            for iid in used_revision_ids:
                self.revised_ids.discard(iid)

            # Remember submitted offers for replies, revisions and list learning.
            for offer in offers:
                iid = str(offer['id'])
                previous = self.offers.get(iid) or {}
                self.offers[iid] = {
                    'round': self.current_round,
                    'rate': int(offer['rate']),
                    'rooms': list(offer['rooms']),
                    'until': int(offer['until']),
                    'release': int(offer['release']),
                    'deposit': int(offer['deposit']),
                    'fee': int(offer['fee']),
                    'previous': previous,
                }

            return action
        except Exception:
            # A malformed action is worse than a conservative no-op.
            return {}


_STRATEGY = Strategy()


def decide(observation: Dict[str, Any]) -> Dict[str, Any]:
    return _STRATEGY.decide(observation)


if __name__ == '__main__':
    import json
    import sys
    print(json.dumps(decide(json.load(sys.stdin)), ensure_ascii=False))
