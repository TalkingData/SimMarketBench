"""Dated common economic conditions, contract rules and actor-specific disclosures.

Cycle and message dates are physical time. Settlement lags and policy effective
periods count shopping clearings. Only the trusted market queries the calendars.
"""
from collections.abc import Mapping
from dataclasses import dataclass, field
from math import expm1, fsum, log1p, prod

from .demand import _count, _name, _number, opportunity_probability
from .sampling import stream


def _state(value):
    if value not in ("normal", "weak"):
        raise ValueError("expected economic state 'normal' or 'weak'")
    return value


def _scale_probability(baseline, scale):
    if scale <= 0:
        return 0.
    if scale == 1 or baseline in (0, 1):
        return baseline
    return -expm1(scale * log1p(-baseline))


@dataclass(frozen=True)
class BusinessCycle:
    """A right-continuous path, fixed for the life of the market."""

    changes: tuple = ((0., "normal"),)

    def __post_init__(self):
        changes = tuple((_number(time, "state date"), _state(state)) for time, state in self.changes)
        if not changes or any(left[0] >= right[0] for left, right in zip(changes, changes[1:])):
            raise ValueError("a cycle needs an initial date and strictly increasing change dates")
        object.__setattr__(self, "changes", changes)

    @classmethod
    def markov(cls, seed, ticks, *, start=0, initial="normal", stay_normal, stay_weak):
        """Draw one transition per scheduled tick strictly after the initial date."""
        seed = _count(seed, "seed")
        start = _number(start, "start date")
        chance = {"normal": stay_normal, "weak": stay_weak}
        for prob in chance.values():
            if not 0 <= _number(prob, "persistence probability") <= 1:
                raise ValueError("persistence probabilities must be in [0,1]")
        state = _state(initial)
        changes = [(start, state)]
        previous = start
        for tick in ticks:
            tick = _number(tick, "cycle tick")
            if tick <= previous:
                raise ValueError("cycle ticks must increase after the initial date")
            if stream(seed, "macro-cycle-v1", tick.hex()).random() >= chance[state]:
                state = "weak" if state == "normal" else "normal"
                changes.append((tick, state))
            previous = tick
        return cls(tuple(changes))

    def adjust_probability(self, baseline, start, end, *, weak_multiplier):
        """Scale an existing window's opportunity hazard by its exposure to weakness."""
        if not 0 <= baseline <= 1 or end <= start or weak_multiplier < 0:
            raise ValueError("invalid opportunity probability, window or exposure")
        weak = fsum(b - a for a, b, state in self.segments(start, end) if state == "weak")
        scale = 1 + (weak_multiplier - 1) * weak / (end - start)
        return _scale_probability(baseline, scale)

    def state_at(self, time):
        time = _number(time, "observation date")
        for since, state in reversed(self.changes):
            if since <= time:
                return state
        raise ValueError("cycle does not cover the beginning of the window")

    def segments(self, start, end):
        """Partition [start,end) at actual changes, with dates in world units."""
        state = self.state_at(start)
        end = _number(end, "window end")
        if end < start:
            raise ValueError("window end precedes start")
        result = []
        previous = start
        for time, following in self.changes:
            if time >= end:
                break
            if time > start and following != state:
                result.append((previous, time, state))
                previous, state = time, following
        if previous < end:
            result.append((previous, end, state))
        return tuple(result)


@dataclass(frozen=True)
class MarketFactor:
    """One shared condition. Exposure values multiply the normal rate in weak periods."""

    name: str
    ticks: tuple = ()
    stay_normal: float = 1.
    stay_weak: float = 1.
    demand_exposure: dict = field(default_factory=dict)  # (audience, layer), opportunity hazard
    media_exposure: dict = field(default_factory=dict)    # (audience, channel), inventory availability
    fixed_cycle: BusinessCycle | None = None

    def __post_init__(self):
        _name(self.name, "market factor")
        ticks = tuple(_number(t, "factor tick") for t in self.ticks)
        if any(a >= b for a, b in zip(ticks, ticks[1:])):
            raise ValueError("market factor ticks must increase")
        object.__setattr__(self, "ticks", ticks)
        for chance in (self.stay_normal, self.stay_weak):
            if not 0 <= _number(chance, "persistence probability") <= 1:
                raise ValueError("factor persistence probabilities must be in [0,1]")
        if self.fixed_cycle is not None:
            if not isinstance(self.fixed_cycle, BusinessCycle):
                raise ValueError("fixed_cycle must be a BusinessCycle")
            if ticks or self.stay_normal != 1 or self.stay_weak != 1:
                raise ValueError("a fixed market factor path cannot also specify random transitions")
        if not self.demand_exposure and not self.media_exposure:
            raise ValueError("a market factor needs an exposed population layer or media pool")
        for field_name in ("demand_exposure", "media_exposure"):
            exposure = getattr(self, field_name)
            if not isinstance(exposure, Mapping):
                raise ValueError("market factor exposures must map pairs of names to multipliers")
            values = {}
            for key, value in exposure.items():
                if not isinstance(key, tuple) or len(key) != 2:
                    raise ValueError("market factor exposure needs a pair of names")
                for part in key:
                    _name(part, "exposure identifier")
                values[key] = _number(value, "weak multiplier", nonnegative=True)
                if field_name == "media_exposure" and values[key] > 1:
                    raise ValueError("media availability multiplier must be in [0,1]")
            object.__setattr__(self, field_name, values)


def _exposure_duration(paths, start, end):
    """Integrate their simultaneous product, including changes within the observation window."""
    if not paths:
        return end - start
    if len(paths) == 1:
        cycle, multiplier = paths[0]
        return fsum((b - a) * (multiplier if state == "weak" else 1.)
                    for a, b, state in cycle.segments(start, end))
    dates = sorted({start, end} | {t for cycle, _ in paths for t, _ in cycle.changes if start < t < end})
    return fsum((b - a) * prod(multiplier for cycle, multiplier in paths if cycle.state_at(a) == "weak")
                for a, b in zip(dates, dates[1:]))


class MarketFactors:
    """Realize each named path once per world. Exposed cells share that same path."""

    def __init__(self, configs, *, seed, start, layers, pools):
        self._paths = {}
        self._demand, self._media = {}, {}
        layers, pools = set(layers), set(pools)
        configs = tuple(configs)
        if not all(isinstance(f, MarketFactor) for f in configs):
            raise ValueError("world market factors must be MarketFactor definitions")
        for factor in sorted(configs, key=lambda f: f.name):
            if factor.name in self._paths:
                raise ValueError("market factor names must be unique")
            if factor.demand_exposure.keys() - layers or factor.media_exposure.keys() - pools:
                raise ValueError("market factor names an unknown population layer or media pool")
            path = factor.fixed_cycle
            if path is None:
                # A named substream preserves the path when other factors or regions are added.
                factor_seed = int(stream(seed, "market-factor-v1", factor.name).bit_generator.random_raw())
                path = BusinessCycle.markov(factor_seed, factor.ticks, start=start,
                                            stay_normal=factor.stay_normal, stay_weak=factor.stay_weak)
            path.state_at(start)
            self._paths[factor.name] = path
            for target, exposures in ((self._demand, factor.demand_exposure),
                                      (self._media, factor.media_exposure)):
                for key, multiplier in exposures.items():
                    if multiplier != 1:
                        target.setdefault(key, []).append((path, multiplier))

    def demand_probabilities(self, baselines, start, end, *, macro=None, days_per_time_unit=1.):
        if end <= start or _number(days_per_time_unit, "days per time unit") <= 0:
            raise ValueError("expected a positive demand window and day conversion")
        legacy = macro.exposures if macro is not None else {}
        result = dict(baselines)
        for key in self._demand.keys() | legacy.keys():
            paths = self._demand.get(key, [])
            if key in legacy:
                daily_rate, multiplier = legacy[key]
                duration = _exposure_duration([*paths, (macro.cycle, multiplier)], start, end)
                result[key] = opportunity_probability(daily_rate, duration * days_per_time_unit)
            else:
                duration = _exposure_duration(paths, start, end)
                result[key] = _scale_probability(baselines[key], duration / (end - start))
        return result

    def media_multipliers(self, start, end):
        if end <= start:
            raise ValueError("expected a positive media window")
        return {key: _exposure_duration(paths, start, end) / (end - start)
                for key, paths in self._media.items()}

    def history(self, start, end):
        return {name: path.segments(start, end) for name, path in self._paths.items()}


def _deliveries(values, released):
    entries = []
    seen = set()
    for actor, time in values:
        _name(actor, "recipient")
        time = _number(time, "delivery date")
        if time < released or actor in seen:
            raise ValueError("each recipient needs one delivery at or after publication")
        entries.append((actor, time))
        seen.add(actor)
    return tuple(sorted(entries))


@dataclass(frozen=True)
class PolicyTerms:
    channel: str
    version: str
    effective_period: int
    settlement_lag: int

    def __post_init__(self):
        _name(self.channel, "channel")
        _name(self.version, "version")
        _count(self.effective_period, "first applicable order period")
        _count(self.settlement_lag, "settlement lag")


@dataclass(frozen=True)
class ChannelPolicy(PolicyTerms):
    """Private by default; the issuing party and channel know from announcement."""

    announced_at: float
    deliveries: tuple = ()
    public_at: float | None = None
    issuer: str | None = None

    def __post_init__(self):
        super().__post_init__()
        _number(self.announced_at, "announcement date")
        if self.public_at is not None and _number(self.public_at, "public release date") < self.announced_at:
            raise ValueError("public release precedes announcement")
        issuer = self.channel if self.issuer is None else self.issuer
        _name(issuer, "issuer")
        object.__setattr__(self, "issuer", issuer)
        object.__setattr__(self, "deliveries", _deliveries(self.deliveries, self.announced_at))

    def terms(self):
        return PolicyTerms(self.channel, self.version, self.effective_period, self.settlement_lag)


@dataclass(frozen=True)
class PolicyNotice(PolicyTerms):
    issuer: str
    announced_at: float
    readable_at: float


@dataclass(frozen=True)
class Indicator:
    """One vintage of the time-weighted business-cycle index.

    Public vintages are available on publication except where a named recipient
    has a delivery delay. Private vintages reach only their listed recipients.
    """

    window_start: float
    window_end: float
    version: str
    published_at: float
    error_sd: float = 0.
    deliveries: tuple = ()
    public: bool = True

    def __post_init__(self):
        _name(self.version, "indicator version")
        for date in (self.window_start, self.window_end, self.published_at):
            _number(date, "indicator date")
        if not self.window_start < self.window_end <= self.published_at:
            raise ValueError("a complete, positive statistical window must precede publication")
        _number(self.error_sd, "indicator error SD", nonnegative=True)
        if type(self.public) is not bool:
            raise ValueError("indicator public flag must be boolean")
        object.__setattr__(self, "deliveries", _deliveries(self.deliveries, self.published_at))


@dataclass(frozen=True)
class IndicatorReading:
    window_start: float
    window_end: float
    version: str
    published_at: float
    value: float
    readable_at: float


@dataclass(frozen=True)
class MacroView:
    notices: tuple[PolicyNotice, ...] = ()
    indicators: tuple[IndicatorReading, ...] = ()


class MacroEnvironment:
    def __init__(self, cycle=None, exposures=None, policies=(), indicators=(), seed=0):
        self.cycle = BusinessCycle() if cycle is None else cycle
        if not isinstance(self.cycle, BusinessCycle):
            raise ValueError("macro cycle must be a BusinessCycle")
        self._exposures = {}
        for layer, (rate, multiplier) in (exposures or {}).items():
            if not isinstance(layer, tuple) or len(layer) != 2:
                raise ValueError("macro exposures require (audience, layer) keys")
            for name in layer:
                _name(name, "layer identifier")
            self._exposures[layer] = (_number(rate, "daily hazard", nonnegative=True),
                                      _number(multiplier, "weak multiplier", nonnegative=True))

        self.policies = tuple(sorted(policies, key=lambda p: (p.channel, p.effective_period)))
        self._terms = {}
        versions = set()
        for policy in self.policies:
            terms = self._terms.setdefault(policy.channel, [])
            key = (policy.channel, policy.version)
            if key in versions or (terms and terms[-1].effective_period == policy.effective_period):
                raise ValueError("duplicate channel policy version or first applicable order period")
            if not terms and policy.effective_period != 0:
                raise ValueError("each regulated channel needs opening terms at period zero")
            terms.append(policy.terms())
            versions.add(key)

        self._seed = _count(seed, "macro seed")
        self.indicators = tuple(sorted(indicators, key=lambda i: (i.published_at, i.window_start,
                                                                  i.window_end, i.version)))
        vintages = set()
        for indicator in self.indicators:
            start, end = indicator.window_start, indicator.window_end
            key = (start, end, indicator.version)
            if key in vintages:
                raise ValueError("duplicate indicator version for a statistical window")
            self.cycle.state_at(start)
            vintages.add(key)

    @property
    def exposures(self):
        return self._exposures.copy()

    def probabilities(self, start, end, *, days_per_time_unit=1.):
        """Integrate one hazard per eligible person across the full shopping window."""
        if _number(days_per_time_unit, "days per time unit") <= 0:
            raise ValueError("days per time unit must be positive")
        if not self._exposures:
            return {}
        spans = self.cycle.segments(start, end)
        weak = fsum(b - a for a, b, state in spans if state == "weak")
        normal = fsum(b - a for a, b, state in spans if state == "normal")
        result = {}
        for layer, (rate, multiplier) in self._exposures.items():
            duration = end - start if multiplier == 1 else normal + multiplier * weak
            result[layer] = opportunity_probability(rate, duration * days_per_time_unit)
        return result

    def terms(self, channel, period):
        """Return the new contract for an order booked this period, if regulated."""
        _count(period, "booking period")
        for terms in reversed(self._terms.get(channel, ())):
            if terms.effective_period <= period:
                return terms
        return None

    def settlement_terms(self, period):
        _count(period, "booking period")
        return {channel: self.terms(channel, period) for channel in self._terms}

    def _index_value(self, indicator):
        start, end = indicator.window_start, indicator.window_end
        segments = self.cycle.segments(start, end)
        weak = fsum(b - a for a, b, state in segments if state == "weak")
        value = -weak / (end - start)
        if indicator.error_sd:
            rng = stream(self._seed, "macro-index-v1", float(start).hex(), float(end).hex(), indicator.version)
            value += float(rng.normal(0., indicator.error_sd))
        return value

    def view(self, actor, now):
        """Freeze only the policy and index fields delivered by the decision cutoff."""
        _name(actor, "actor")
        _number(now, "decision cutoff")
        notices = []
        for p in self.policies:
            dates = [date for recipient, date in p.deliveries if recipient == actor]
            if actor in (p.issuer, p.channel):
                dates.append(p.announced_at)
            if p.public_at is not None:
                dates.append(p.public_at)
            if dates and min(dates) <= now:
                notices.append(PolicyNotice(p.channel, p.version, p.effective_period,
                                            p.settlement_lag, p.issuer, p.announced_at, min(dates)))
        notices.sort(key=lambda p: (p.readable_at, p.channel, p.effective_period))
        readings = []
        for i in self.indicators:
            date = dict(i.deliveries).get(actor, i.published_at if i.public else None)
            if date is not None and date <= now:
                value = self._index_value(i)
                readings.append(IndicatorReading(i.window_start, i.window_end, i.version,
                                                 i.published_at, value, date))
        readings.sort(key=lambda i: (i.readable_at, i.published_at, i.window_start, i.window_end, i.version))
        return MacroView(tuple(notices), tuple(readings))
