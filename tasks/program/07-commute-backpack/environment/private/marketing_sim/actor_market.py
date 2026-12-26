"""Simultaneous actor policies clearing against a shared MarketEngine."""
from dataclasses import dataclass
from json import dumps

from .actors import ActorMemory, ActorPolicy, ActorReceipt, commit_decision, decide, freeze_view
from .market_engine import MarketEngine
from .trade_actors import SalesPlan, quote_menu, settle_sales


@dataclass(frozen=True)
class _State:
    memories: dict
    receipts: tuple
    rounds: dict  # slot -> (menus and standing quotes, executed decisions)
    pending_sales: tuple = ()


class ActorMarket:
    """Trusted runner. Participants see only their frozen view and their own memory.

    The world supplies authorized Request batches for advertisers and SalesPlan
    entries for sellers. A plan ID denotes comparable versions across rounds.
    Advertisers learn from paid placements delivered. A seller learns once all
    attributed orders and remittances close, from its realized sales proceeds
    less the plan's actual advertising and contractual fulfillment fees.
    Report lag is measured in operating decisions starting at period zero.
    A zero-lag outcome arrives after clearing, when all current choices are fixed.
    An optional per-actor plan selector replaces the usual decision rule with a
    pure function of that actor's frozen opening view. Returning an unaffordable
    authorized plan invokes the policy's fallback; returning None means sit out.
    """

    def __init__(self, market: MarketEngine, policies, *, seed=0, report_lag=1,
                 plan_readers=None, sales_actors=(), plan_selectors=None):
        if type(seed) is not int or seed < 0 or type(report_lag) is not int or report_lag < 0:
            raise ValueError("seed and report lag must be nonnegative integers")
        self._market = market
        # Queries and round submission share the clearing engine's commit boundary.
        self._lock = market._lock
        self._policies = dict(policies)
        if not self._policies or not all(isinstance(p, ActorPolicy) for p in self._policies.values()):
            raise ValueError("each actor requires a policy")
        # A selector is an explicit diagnostic policy: a pure function of its
        # own frozen view. Its requested plan still goes through the cash check.
        self._selectors = dict(plan_selectors or {})
        if (self._selectors.keys() - self._policies.keys()
                or not all(callable(rule) for rule in self._selectors.values())):
            raise ValueError("plan selectors require a callable for each named participant")
        if isinstance(sales_actors, str):
            raise ValueError("sales_actors must be a collection of participants")
        self._sellers = frozenset(sales_actors)
        if not self._sellers <= self._policies.keys():
            raise ValueError("unknown seller in actor configuration")
        for actor, policy in self._policies.items():
            if actor in self._sellers:
                market.trade_report(actor)
            else:
                market.report(actor)
            if policy.follow_actor is not None and (
                    policy.follow_actor not in self._policies or policy.follow_actor == actor):
                raise ValueError("a followed actor must be another participant")
        self._readers = {}
        for actor, readers in (plan_readers or {}).items():
            if isinstance(readers, str):
                raise ValueError("plan readers must be a collection of participants")
            readers = frozenset(readers)
            if actor not in self._policies or not readers <= self._policies.keys():
                raise ValueError("unknown participant in plan disclosure")
            self._readers[actor] = tuple(sorted(readers - {actor}))
        self._seed = seed
        self._lag = report_lag
        self._state = _State({a: ActorMemory(a) for a in self._policies}, (), {})

    def view(self, actor):
        """Released observations at the next decision boundary, before a menu is provided."""
        with self._lock:
            if actor not in self._policies:
                raise ValueError("unknown actor")
            return freeze_view(actor, len(self._state.rounds), (), self._state.receipts,
                               macro=self._market.macro_view(actor))

    def memory(self, actor):
        with self._lock:
            if actor not in self._policies:
                raise ValueError("unknown actor")
            return self._state.memories[actor]

    def _menus(self, slot, menus):
        if menus.keys() != self._policies.keys():
            raise ValueError("provide an authorized menu for every participant")
        normalized = {}
        for actor, plans in menus.items():
            normalized[actor] = {}
            for plan, entry in plans.items():
                if not isinstance(plan, str) or not plan:
                    raise ValueError("expected a nonempty plan identifier")
                if actor in self._sellers:
                    if not isinstance(entry, SalesPlan) or any(q.seller != actor for q in entry.quotes):
                        raise ValueError("a seller can publish only its own authorized quotes")
                    if entry.quotes and not self._market.is_trade_slot(slot):
                        raise ValueError("offers require a shopping slot")
                else:
                    if isinstance(entry, SalesPlan):
                        raise ValueError("only sellers can publish sales plans")
                    entry = SalesPlan((), tuple(entry))
                if any(r.actor != actor or r.slot != slot for r in entry.requests):
                    raise ValueError("each plan must name its authorized actor and decision slot")
                normalized[actor][plan] = entry
        return normalized

    def _receipts(self, slot, period, decisions, rows):
        released = period + self._lag
        receipts = []
        for actor, decision in decisions.items():
            if decision.plan is None:
                continue
            arguments = dict(actor=actor, decision_id=slot, plan=decision.plan,
                             event_period=period, through_period=period, release_period=released)
            if actor not in self._sellers or not self._market.is_trade_slot(slot):
                own = rows.get(actor, ())
                spend = sum(r["paid"] for r in own)
                result = -spend if actor in self._sellers else sum(r["delivered"] for r in own)
                receipts.append(ActorReceipt(
                    dumps([slot, actor, "outcome"]), **arguments,
                    result=result, spend=spend))
            readers = self._readers.get(actor)
            if readers:
                receipts.append(ActorReceipt(
                    dumps([slot, actor, "plan"]), **arguments,
                    result=None, complete=False, readers=readers))
        return tuple(receipts)

    def run(self, slot, menus, *, standing_quotes=()):
        """Execute one batch. Sellers may also advertise between shopping slots.

        In seller mode the selected quotes plus the world's standing quotes form
        the entire published offer set for new business in that shopping period.
        Advance unsettled orders through this runner, with empty menus when idle,
        so its learning receipts include every shipment and remittance.
        """
        with self._lock:
            if not isinstance(slot, str) or not slot:
                raise ValueError("expected a decision slot ID")
            menus = self._menus(slot, menus)
            standing = quote_menu(standing_quotes)
            shopping = self._market.is_trade_slot(slot)
            if standing and (not self._sellers or not shopping):
                raise ValueError("standing quotes require a seller decision at a shopping slot")
            if any(q.seller in self._sellers for q in standing):
                raise ValueError("a managed seller publishes through its chosen plan")
            signature = menus, standing
            state = self._state
            if slot in state.rounds:
                original, decisions = state.rounds[slot]
                if signature != original:
                    raise ValueError("completed slot reused with a different menu")
                return dict(decisions)

            period = len(state.rounds)
            booking_period = self._market.current_shopping_period()
            if (self._market.macro_enabled and shopping and booking_period is None
                    and any(entry.quotes for plans in menus.values() for entry in plans.values())):
                # Contract choices use the shopping opening's terms. Reject regardless
                # of the private future calendar, before asking any selector to act.
                raise ValueError("advance advertising slots before a seller chooses shopping offers")
            decisions, memories, requests, sales = {}, {}, [], {}
            for actor in sorted(menus):
                plans = menus[actor]
                feasible = [plan for plan, entry in plans.items()
                            if self._market.can_reserve(actor, entry.requests, through=slot)]
                # Only a seller with an offer on a channel can inspect its
                # effective contract. Earlier announcements have separate readers.
                channels = sorted({q.channel for entry in plans.values() for q in entry.quotes
                                   if booking_period is not None and q.first <= booking_period <= q.last})
                terms = tuple(t for channel in channels
                              if (t := self._market.applicable_terms(channel)) is not None)
                cash = self._market.opening_available_cash(actor, through=slot)
                view = freeze_view(actor, period, feasible, state.receipts,
                                   macro=self._market.macro_view(actor), terms=terms,
                                   authorized_plans=plans, available_cash=cash)
                memory = state.memories[actor]
                decision = decide(self._policies[actor], memory, view,
                                  decision_id=slot, seed=self._seed,
                                  plan_selector=self._selectors.get(actor))
                decisions[actor] = decision
                memories[actor] = commit_decision(memory, decision)
                if decision.plan is not None:
                    requests.extend(plans[decision.plan].requests)
                    if actor in self._sellers:
                        sales[actor] = plans[decision.plan]

            def prepare_state(rows, trade_reports=()):
                receipts = self._receipts(slot, period, decisions, rows)
                pending = state.pending_sales
                if self._sellers and shopping:
                    if len(trade_reports) != 1 or trade_reports[0]["slot"] != slot:
                        raise ValueError("seller decisions require one shopping period per round")
                    pending, sales_receipts = settle_sales(
                        pending, decisions, sales, rows, trade_reports[0], slot, period, self._lag)
                    receipts += sales_receipts
                elif self._sellers and trade_reports:
                    raise ValueError("an advertising round cannot skip a seller's shopping period")
                rounds = dict(state.rounds)
                rounds[slot] = (signature, decisions)
                return _State(memories, state.receipts + receipts, rounds, pending)

            if self._sellers:
                quotes = None
                if shopping:
                    quotes = standing + tuple(q for plan in sales.values() for q in plan.quotes)
                self._state = self._market.decide(slot, requests, through=slot, quotes=quotes,
                                                  prepare_trade_feedback=prepare_state)
            else:
                self._state = self._market.decide(slot, requests, through=slot,
                                                  prepare_feedback=prepare_state)
            return dict(decisions)
