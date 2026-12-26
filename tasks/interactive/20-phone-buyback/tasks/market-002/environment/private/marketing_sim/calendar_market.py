"""Ordered market openings and dated obligations for a period-based world."""
from dataclasses import dataclass
from itertools import accumulate
from json import dumps, loads
from threading import RLock


@dataclass(frozen=True)
class CalendarDefinition:
    """Each decision window spans operating periods, followed by a settlement tail.

    By default queues run first every day and venues trade in declaration
    order through the last operating day. Optional phases give each queue
    and venue its place in the day and its inclusive last day, including
    the settlement tail. The rule implementation and its configuration are
    identified by rules_hash when restoring a WorldCheckpoint.
    """

    id: str
    version: str
    windows: tuple[int, ...]
    clearing_periods: int
    venues: tuple[str, ...]
    queues: tuple[str, ...]
    rules_hash: str
    phases: tuple[tuple[str, int], ...] = ()

    def __post_init__(self):
        if (type(self.windows) is not tuple or not self.windows
                or any(type(n) is not int or n <= 0 for n in self.windows)):
            raise ValueError("expected positive decision window lengths")
        if type(self.clearing_periods) is not int or self.clearing_periods < 0:
            raise ValueError("expected a nonnegative number of clearing periods")
        for names in (self.venues, self.queues):
            if (type(names) is not tuple or any(not isinstance(n, str) or not n for n in names)
                    or len(names) != len(set(names))):
                raise ValueError("expected an ordered tuple of distinct names")
        if not isinstance(self.rules_hash, str) or not self.rules_hash:
            raise ValueError("expected a rules fingerprint")
        if type(self.phases) is not tuple:
            raise ValueError("calendar phases must be an ordered tuple")
        if self.phases:
            names = self.queues + self.venues
            if len(names) != len(set(names)):
                raise ValueError("calendar phases require distinct queue and venue names")
            last = sum(self.windows) + self.clearing_periods
            missing = set(names)
            for phase in self.phases:
                if (type(phase) is not tuple or len(phase) != 2
                        or not isinstance(phase[0], str) or phase[0] not in missing):
                    raise ValueError("each calendar phase must name one declared queue or venue once")
                name, through_day = phase
                if type(through_day) is not int or not 1 <= through_day <= last:
                    raise ValueError("phase end must be a day in the calendar")
                missing.remove(name)
            if missing:
                raise ValueError("calendar phases must cover all queues and venues")


def freeze_inputs(inputs):
    """Take an immutable snapshot of JSON inputs. Key order is part of execution order."""
    if inputs is None:
        return None
    if type(inputs) is not dict:
        raise ValueError("calendar inputs must be a JSON object")
    try:
        encoded = dumps(inputs, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError("calendar inputs must contain JSON values") from exc
    if loads(encoded) != inputs:
        raise ValueError("calendar inputs must contain JSON objects with string keys and arrays")
    return encoded


class CalendarConditions:
    """Private JSON conditions resolved on first use in a day, in execution order."""

    def __init__(self, recorded=None):
        self.recorded = recorded
        self.rows = {}

    def get(self, key, compute):
        if key not in self.rows:
            if self.recorded is None:
                value = dumps(compute(), allow_nan=False, separators=(",", ":"))
            else:
                index = len(self.rows)
                if index >= len(self.recorded) or self.recorded[index][0] != key:
                    raise ValueError("calendar condition does not match the recorded opening")
                value = self.recorded[index][1]
            self.rows[key] = value
        return loads(self.rows[key])

    def finish(self):
        rows = tuple(self.rows.items())
        if self.recorded is not None and rows != self.recorded:
            raise ValueError("unused recorded calendar conditions")
        return rows


class CalendarMarket:
    """Execute a day's shared accounts, queues and venues inside a World decision.

    The factory returns fresh, deterministic rules for a seed. Rules expose
    accounts and queues and implement begin, resolve, trade, end_day and
    close_window. All mutable state belongs to that instance. Rebuilding it
    from committed inputs is needed only after a failure or on restoration.
    """

    def __init__(self, definition, factory, seed, *, initial_conditions=None):
        if not callable(factory) or type(seed) is not int or seed < 0:
            raise ValueError("a calendar requires a rules factory and a nonnegative integer seed")
        self.definition = definition
        self._factory = factory
        self._seed = seed
        self.initial_conditions = initial_conditions
        self.rules = self._initial_rules()
        self._lock = RLock()
        ends = tuple(accumulate(definition.windows))
        self._first = frozenset((1, *(n + 1 for n in ends[:-1])))
        self._last = frozenset(ends)
        self._last_operating = ends[-1]
        last = ends[-1] + definition.clearing_periods
        self.slots = tuple(str(p) for p in range(1, last + 1))
        if definition.phases:
            self._phases = [(name, end, name in definition.queues) for name, end in definition.phases]
        else:
            self._phases = ([(name, last, True) for name in definition.queues]
                            + [(name, ends[-1], False) for name in definition.venues])
        self.period = 0

    def _initial_rules(self):
        rules = self._factory(self._seed)
        for account in rules.accounts:
            account.advance(1)
        # Capture the handover before any view or decision. A rollback or
        # restored checkpoint reads exactly the same conditions as the first run.
        opening = CalendarConditions(self.initial_conditions)
        initialize = getattr(rules, "initialize_calendar", None)
        if initialize is not None:
            initialize(opening)
        self.initial_conditions = opening.finish()
        return rules

    def needs_inputs(self, period):
        return period in self._first

    def _execute(self, rules, period, inputs):
        if inputs is not None:
            if not isinstance(inputs, str):
                raise ValueError("expected serialized opening inputs in decision journal")
            action = loads(inputs)
            if type(action) is not dict:
                raise ValueError("expected a JSON object in decision journal")
            rules.begin(action)
        for account in rules.accounts:
            account.advance(period)
        for name, through_day, is_queue in self._phases:
            if period > through_day:
                continue
            if is_queue:
                for item in rules.queues[name].pop(period, ()):
                    rules.resolve(name, item, period)
            else:
                rules.trade(name, period)
        rules.end_day(period)
        if period in self._last:
            rules.close_window()
            if period < self._last_operating:
                for account in rules.accounts:
                    account.advance(period + 1)

    def _execute_recorded(self, rules, period, inputs, recorded):
        if not hasattr(rules, "calendar_conditions"):
            if recorded:
                raise ValueError("calendar rules do not consume recorded conditions")
            self._execute(rules, period, inputs)
            return ()
        conditions = CalendarConditions(recorded)
        rules.calendar_conditions = conditions
        try:
            self._execute(rules, period, inputs)
            return conditions.finish()
        finally:
            rules.calendar_conditions = None

    def apply(self, inputs, committed, recorded=None):
        period = self.period + 1
        if self.needs_inputs(period) != (inputs is not None):
            raise ValueError("calendar inputs are required exclusively at the start of a decision window")
        try:
            conditions = self._execute_recorded(self.rules, period, inputs, recorded)
        except Exception:
            # A failed day can already have posted cash or consumed a queue.
            # Keep the lock and replace the entire instance before exposing it.
            restored = self._initial_rules()
            for event in committed:
                if event.accepted:
                    self._execute_recorded(restored, int(event.decision.slot), event.decision.inputs, event.conditions)
            self.rules = restored
            raise
        self.period = period
        return conditions

    def audit(self):
        return dict(period=self.period,
                    accounts=[dict(period=a.period, cash=a.cash, held=a.held, receivable=a.receivable)
                              for a in self.rules.accounts],
                    pending={name: {day: len(items) for day, items in self.rules.queues[name].items()}
                             for name in self.definition.queues})
