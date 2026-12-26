"""Simultaneous operating decisions from dated, explicitly disclosed observations."""
from dataclasses import dataclass, field, KW_ONLY
from math import isfinite

from .macro import MacroView, PolicyTerms
from .sampling import stream


def _identifier(value):
    if not isinstance(value, str) or not value:
        raise ValueError("expected a nonempty identifier")


def _period(value):
    if type(value) is not int or value < 0:
        raise ValueError("expected a nonnegative integer period")


def _number(value):
    if type(value) not in (float, int) or not isfinite(value):
        raise ValueError("expected a finite number")


def _names(values):
    if isinstance(values, str):
        raise ValueError("expected a collection of identifiers")
    values = tuple(values)
    for value in values:
        _identifier(value)
    return tuple(sorted(set(values)))


@dataclass(frozen=True)
class ActorReceipt:
    """One immutable publication. Readers in addition to its owner are opt-in."""

    id: str
    actor: str
    decision_id: str
    plan: str
    event_period: int
    through_period: int
    release_period: int
    result: float | None
    _: KW_ONLY
    spend: int | None = None
    readers: tuple[str, ...] = ()
    complete: bool = True

    def __post_init__(self):
        for identifier in (self.id, self.actor, self.decision_id, self.plan):
            _identifier(identifier)
        for period in (self.event_period, self.through_period, self.release_period):
            _period(period)
        if not self.event_period <= self.through_period <= self.release_period:
            raise ValueError("publication periods must be in chronological order")
        if type(self.complete) is not bool:
            raise ValueError("complete must be a boolean")
        if self.result is not None or self.complete:
            _number(self.result)
        if self.spend is not None and (type(self.spend) is not int or self.spend < 0):
            raise ValueError("spend must be a nonnegative integer")
        object.__setattr__(self, "readers", _names(self.readers))


@dataclass(frozen=True)
class ActorView:
    actor: str
    period: int
    feasible_plans: tuple[str, ...]
    receipts: tuple[ActorReceipt, ...]
    _: KW_ONLY
    macro: MacroView = field(default_factory=MacroView)
    terms: tuple[PolicyTerms, ...] = ()
    authorized_plans: tuple[str, ...] | None = None
    available_cash: int | None = None

    def __post_init__(self):
        _identifier(self.actor)
        _period(self.period)
        object.__setattr__(self, "feasible_plans", _names(self.feasible_plans))
        authorized = self.feasible_plans if self.authorized_plans is None else _names(self.authorized_plans)
        if not set(self.feasible_plans).issubset(authorized):
            raise ValueError("each feasible plan must be authorized")
        object.__setattr__(self, "authorized_plans", authorized)
        object.__setattr__(self, "terms", tuple(self.terms))
        if self.available_cash is not None and (type(self.available_cash) is not int or self.available_cash < 0):
            raise ValueError("available cash must be a nonnegative integer")
        visible = {}
        for receipt in self.receipts:
            if receipt.release_period > self.period:
                continue
            if self.actor != receipt.actor and self.actor not in receipt.readers:
                continue
            if receipt.id in visible and visible[receipt.id] != receipt:
                raise ValueError("conflicting publications with the same id")
            visible[receipt.id] = receipt
        ordered = sorted(visible.values(), key=lambda item: (item.release_period, item.id))
        object.__setattr__(self, "receipts", tuple(ordered))

    @property
    def notices(self):
        return self.macro.notices

    @property
    def indicators(self):
        return self.macro.indicators


def freeze_view(actor, period, feasible_plans, receipts, *, macro=None, terms=(),
                authorized_plans=None, available_cash=None):
    """Combine the actor's dated publications with its own current menu and wallet."""
    return ActorView(actor, period, feasible_plans, receipts, macro=macro if macro is not None else MacroView(),
                     terms=terms, authorized_plans=authorized_plans, available_cash=available_cash)


@dataclass(frozen=True, init=False)
class ActorPolicy:
    """Plan IDs include their version and refer to one comparable outcome measure."""

    _initial: tuple[tuple[str, float], ...]
    fixed_plan: str | None
    fallback_plan: str | None
    follow_actor: str | None
    alpha: float
    epsilon: float

    def __init__(self, initial_scores, *, fixed_plan=None, fallback_plan=None,
                 alpha=.5, epsilon=0., follow_actor=None):
        for name in (fixed_plan, fallback_plan, follow_actor):
            if name is not None:
                _identifier(name)
        if fixed_plan is not None and follow_actor is not None:
            raise ValueError("choose one policy mode")
        scores = dict(initial_scores)
        for name, score in scores.items():
            _identifier(name)
            _number(score)
        for rate in (alpha, epsilon):
            _number(rate)
            if not 0 <= rate <= 1:
                raise ValueError("learning and exploration rates must be in [0, 1]")
        object.__setattr__(self, "_initial", tuple(sorted(scores.items())))
        object.__setattr__(self, "fixed_plan", fixed_plan)
        object.__setattr__(self, "fallback_plan", fallback_plan)
        object.__setattr__(self, "follow_actor", follow_actor)
        object.__setattr__(self, "alpha", alpha)
        object.__setattr__(self, "epsilon", epsilon)

    @property
    def initial_scores(self):
        return dict(self._initial)


@dataclass(frozen=True)
class _Execution:
    decision_id: str
    period: int
    plan: str | None
    explored: bool
    estimates: tuple[tuple[str, float], ...]
    observations: tuple[ActorReceipt, ...]


@dataclass(frozen=True)
class ActorMemory:
    actor: str
    executions: tuple[_Execution, ...] = ()

    def __post_init__(self):
        _identifier(self.actor)
        object.__setattr__(self, "executions", tuple(self.executions))

    @property
    def scores(self):
        return dict(self.executions[-1].estimates) if self.executions else {}


@dataclass(frozen=True)
class ActorDecision:
    """Pure proposal plus the frozen information available when it was made.

    Requested plan precedes the fallback for fixed, follower and custom rules.
    The receipt learner ranks feasible plans, so its request is always executable.
    """

    _opening: ActorMemory = field(repr=False)
    _execution: _Execution
    requested_plan: str | None
    # An unused observation does not change an otherwise identical policy decision.
    view: ActorView = field(compare=False, repr=False)

    @property
    def decision_id(self):
        return self._execution.decision_id

    @property
    def plan(self):
        return self._execution.plan

    @property
    def feasible_plans(self):
        return self.view.feasible_plans

    @property
    def available_cash(self):
        return self.view.available_cash

    @property
    def explored(self):
        return self._execution.explored

    @property
    def used_receipts(self):
        return tuple(item.id for item in self._execution.observations)

    @property
    def scores(self):
        return dict(self._execution.estimates)


def decide(policy: ActorPolicy, memory: ActorMemory, view: ActorView, *, decision_id, seed,
           plan_selector=None):
    _identifier(decision_id)
    if view.actor != memory.actor or policy.follow_actor == view.actor:
        raise ValueError("actor or peer does not match the decision maker")
    executions = {record.decision_id: record for record in memory.executions}
    if decision_id in executions or (memory.executions and view.period <= memory.executions[-1].period):
        raise ValueError("each new decision must advance its actor's period and id")

    scores = policy.initial_scores
    scores.update(memory.scores)
    published = {item.id: item for step in memory.executions for item in step.observations}
    settled = {item.decision_id: item for item in published.values()
               if item.actor == view.actor and item.complete}
    used = []
    peer_reports = [item for item in published.values() if item.actor == policy.follow_actor]
    feedback = plan_selector is None and policy.fixed_plan is None and policy.follow_actor is None
    for item in view.receipts:
        if item.id in published:
            if item != published[item.id]:
                raise ValueError("a consumed publication changed")
            continue
        if plan_selector is None and item.actor == policy.follow_actor:
            used.append(item)
            peer_reports.append(item)
        if feedback and item.actor == view.actor and item.complete:
            execution = executions.get(item.decision_id)
            if execution is None or execution.plan != item.plan or execution.period > item.event_period:
                raise ValueError("outcome does not match an executed plan and period")
            previous = settled.get(item.decision_id)
            if previous is not None:
                if previous.result != item.result or previous.spend != item.spend:
                    raise ValueError("conflicting final outcomes for the same execution")
                continue
            if item.plan not in scores:
                raise ValueError("the executed plan needs an initial score")
            old = scores[item.plan]
            scores[item.plan] = (1 - policy.alpha) * old + policy.alpha * item.result
            settled[item.decision_id] = item
            used.append(item)

    feasible = view.feasible_plans
    explored = False
    if feedback:
        if not set(feasible) <= scores.keys():
            raise ValueError("each feasible plan needs an initial score")
        plan = None
        if feasible:
            rng = stream(seed, "actor", view.actor, view.period, decision_id, "explore")
            explored = bool(rng.random() < policy.epsilon)
            choices = feasible
            if not explored:
                best = max(scores[name] for name in feasible)
                choices = tuple(name for name in feasible if scores[name] == best)
            rng = stream(seed, "actor", view.actor, view.period, decision_id, "choose")
            plan = choices[int(rng.integers(len(choices)))]
        requested = plan
    else:
        plan = policy.fixed_plan
        if plan_selector is not None:
            plan = plan_selector(view) if view.authorized_plans else None
            if plan is not None and plan not in view.authorized_plans:
                raise ValueError("selector must return an authorized plan or None")
        elif peer_reports:
            # A late report about older activity cannot undo a newer observed action.
            latest = max(peer_reports, key=lambda r: (r.event_period, r.release_period, r.id))
            plan = latest.plan
        requested = plan
        if plan not in feasible and (plan_selector is None or plan is not None):
            plan = policy.fallback_plan if policy.fallback_plan in feasible else None

    record = _Execution(decision_id, view.period, plan, explored, tuple(sorted(scores.items())), tuple(used))
    return ActorDecision(memory, record, requested, view)


def commit_decision(memory: ActorMemory, decision: ActorDecision):
    """Commit once. An exact retry on this branch also works after later rounds."""
    opening = decision._opening
    record = decision._execution
    if memory == opening:
        return ActorMemory(memory.actor, memory.executions + (record,))
    length = len(opening.executions)
    if (memory.actor == opening.actor and len(memory.executions) > length
            and memory.executions[length] == record and memory.executions[:length] == opening.executions):
        return memory
    raise ValueError("proposal was prepared from a different actor snapshot")
