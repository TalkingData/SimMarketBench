"""Cash settlement and dated purchases of shared weekend service capacity."""

from collections import Counter, defaultdict
from hashlib import sha256
import json

from marketing_sim.macro import ChannelPolicy, MacroEnvironment
from marketing_sim.sampling import stream


OPENING_CASH_FEN = 10_000_000
AFTERSALES_DAYS = 3


def _amount(value):
    if type(value) is not int or value < 0:
        raise ValueError("expected nonnegative integer amount")
    return value


class Finance:
    """Order cost is encumbered at booking. Receipts become spendable only on payout."""

    def __init__(self, seed):
        rng = stream(seed, "cleaning-v2-clearing-calendar")
        first = int(rng.integers(43, 72))
        second = int(rng.integers(113, 147))
        self.platform = MacroEnvironment(
            policies=[
                ChannelPolicy("platform", "opening", 0, 7, announced_at=0, public_at=0),
                ChannelPolicy(
                    "platform", "peak", first, 14, announced_at=first - 7, public_at=first - 7
                ),
                ChannelPolicy(
                    "platform", "late", second, 5, announced_at=second - 7, public_at=second - 7
                ),
            ]
        )
        self.day = 0
        self.cash_fen = OPENING_CASH_FEN
        self.holds = {}
        self.held_fen = 0
        self.receivable_fen = 0
        self.payouts = Counter()
        self.refunds = defaultdict(Counter)
        self.gross_fen = self.refund_fen = self.paid_out_fen = 0
        self.costs = Counter()
        self.order_journal = []

    @property
    def available_fen(self):
        return self.cash_fen - self.held_fen

    def open_day(self, day):
        if day == self.day:
            return
        if day != self.day + 1:
            raise ValueError("cash calendar must advance one day at a time")
        self.day = day
        for due, amount in self.refunds.pop(day, {}).items():
            self.refund_fen += amount
            self.receivable_fen -= amount
            self.payouts[due] -= amount
        paid = self.payouts.pop(day, 0)
        self.paid_out_fen += paid
        self.cash_fen += paid
        self.receivable_fen -= paid

    def spend(self, amount, kind):
        if _amount(amount) > self.available_fen:
            return False
        self.cash_fen -= amount
        self.costs[kind] += amount
        return True

    def hold(self, order_key, amount):
        _amount(amount)
        if order_key in self.holds:
            raise ValueError("duplicate confirmed order")
        if amount > self.available_fen:
            return False
        terms = self.platform.terms("platform", self.day)
        self.holds[order_key] = (amount, self.day, terms.settlement_lag)
        self.held_fen += amount
        return True

    def cancel(self, order_key):
        amount, _, _ = self.holds.pop(order_key)
        self.held_fen -= amount

    def complete(self, order_key, day, price_fen, cost_fen, refund_bool):
        _amount(price_fen)
        _amount(cost_fen)
        held, signed, lag = self.holds[order_key]
        if day != self.day or cost_fen > held:
            raise ValueError("completion exceeds the booked funds or has the wrong date")
        self.cancel(order_key)
        self.spend(cost_fen, "fulfillment")
        self.gross_fen += price_fen
        self.receivable_fen += price_fen
        due = day + lag
        self.payouts[due] += price_fen
        if refund_bool:
            # Pending after-sales outcomes stay private until their actual posting date.
            self.refunds[day + AFTERSALES_DAYS][due] += price_fen
        self.order_journal.append(
            dict(
                order=str(order_key),
                signed_day=signed,
                completed_day=day,
                due_day=due,
                price_fen=price_fen,
                cost_fen=cost_fen,
                refund_day=day + AFTERSALES_DAYS if refund_bool else None,
            )
        )

    def view(self, day):
        notices = self.platform.view("chain", day).notices
        return dict(
            cash_fen=self.cash_fen,
            held_fen=self.held_fen,
            available_fen=self.available_fen,
            receivable_fen=self.receivable_fen,
            gross_completed_fen=self.gross_fen,
            posted_refund_fen=self.refund_fen,
            paid_out_fen=self.paid_out_fen,
            costs_fen=dict(self.costs),
            due_by_day_fen={str(d): v for d, v in sorted(self.payouts.items()) if v},
            current_lag_days=self.platform.terms("platform", day).settlement_lag,
            notices=[
                dict(
                    version=n.version,
                    announced_day=int(n.announced_at),
                    effective_day=n.effective_period,
                    lag_days=n.settlement_lag,
                )
                for n in notices
            ],
        )

    def finish(self):
        gain = self.gross_fen - self.refund_fen - sum(self.costs.values())
        if (
            self.holds
            or self.held_fen
            or self.receivable_fen
            or self.payouts
            or self.refunds
            or self.paid_out_fen != self.gross_fen - self.refund_fen
            or self.cash_fen != OPENING_CASH_FEN + gain
        ):
            raise RuntimeError("orders, escrow, receivables and cash did not reconcile")
        journal = self.order_journal
        if (
            sum(r["price_fen"] for r in journal) != self.gross_fen
            or sum(r["price_fen"] for r in journal if r["refund_day"]) != self.refund_fen
            or sum(r["cost_fen"] for r in journal) != self.costs["fulfillment"]
        ):
            raise RuntimeError("individual service orders disagree with the cash ledger")
        journal_hash = sha256(
            json.dumps(journal, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return dict(
            opening_cash_fen=OPENING_CASH_FEN,
            closing_cash_fen=self.cash_fen,
            gross_completed_fen=self.gross_fen,
            refund_fen=self.refund_fen,
            net_receipts_fen=self.paid_out_fen,
            costs_fen=dict(self.costs),
            pending_fen=self.receivable_fen,
            held_fen=self.held_fen,
            operating_gain_fen=gain,
            completed_order_count=len(journal),
            order_journal_sha256=journal_hash,
            completed_order_sample=journal[:3],
        )


