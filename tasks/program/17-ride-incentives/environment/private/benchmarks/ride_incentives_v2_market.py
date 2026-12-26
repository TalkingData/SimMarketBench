"""City ride competition with multi-day service calendars, app choice and funded incentives."""

from collections import defaultdict
from copy import deepcopy
from dataclasses import replace
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import ride_incentives_market as original
from benchmarks import ride_incentives_v11_market as earlier
from marketing_sim import adstock, macro, sampling, world

VERSION = "2.0.0"
ROUNDS, CLEARING_ROUNDS, OPERATING_DAYS = (
    earlier.ROUNDS,
    earlier.CLEARING_ROUNDS,
    earlier.OPERATING_DAYS,
)
CLEARING_PERIOD_UNIT, ZONES, SLOTS = earlier.CLEARING_PERIOD_UNIT, earlier.ZONES, earlier.SLOTS
DRIVERS, PANEL, N = earlier.DRIVERS, earlier.PANEL, earlier.N
OPENING, FARE, DRIVER_BASE, SERVICE = (
    earlier.OPENING,
    earlier.FARE,
    earlier.DRIVER_BASE,
    earlier.SERVICE,
)
PROJECT_FEE, LAG, TARIFF = earlier.PROJECT_FEE, earlier.LAG, earlier.TARIFF
InvalidAction = earlier.InvalidAction
packed, unpacked, tape = earlier.packed, earlier.unpacked, earlier.tape
decode_dispatch = earlier.decode_dispatch
INCENTIVE_FUND = 15_000_000


def authorize(terms, balance):
    """One joint clearance in fen, then whole campaign contacts only."""
    requests = {
        (s, z, j): int(terms[s, z, j]) * int(terms[s, z, j + 1])
        for s in range(3)
        for z in range(3)
        for j in (0, 2)
    }
    amounts = sampling.apportion(requests, int(balance), offset=0.5)
    approved = terms.copy()
    for (s, z, j), amount in amounts.items():
        price = int(terms[s, z, j])
        approved[s, z, j + 1] = amount // price if price else 0
    return approved


class Books(earlier.Books):
    def __init__(self, data, panel):
        super().__init__(data, panel)
        self.day = self.slot = 0
        self.wave = np.array(data["demand_wave"])
        self.supply = np.array(data["supply_wave"])
        self.commute = np.array(data["driver_commute"])
        self.wages = adstock.Adstock(np.zeros(2 * DRIVERS), 0.86)
        self.duties = adstock.Adstock(np.zeros(2 * DRIVERS), 0.86)
        self.unpaid = adstock.Adstock(np.zeros(2 * DRIVERS), 0.86)
        self.pressure = adstock.Adstock(np.zeros(18), 0.62)
        self.defence = data["defence"]
        self.last_prices = np.zeros((3, 3, 2))
        self.last_costs = np.zeros((3, 3), int)

    def rival_terms(self):
        # The other desk can respond to yesterday's published face amounts and
        # its own failed rides, vehicle slack and payout history, not our receipts.
        requests, online, trips = self.prior[1].transpose(2, 0, 1)
        shortage = np.maximum(0, requests - trips) / (250 + online)
        slack = np.maximum(0, online - requests) / (250 + online)
        productivity = trips / (trips + self.last_costs / 320 + 40)
        last = self.last_prices / 200
        attention = np.stack((slack, shortage), axis=2)
        attention *= 1.0 + 0.45 * productivity[:, :, None]
        attention += self.defence * last
        self.pressure.decay()
        self.pressure.add(attention.ravel())
        value = 0.34 * self.rival_focus[:, :, None] + 0.55 * self.pressure.values.reshape(3, 3, 2)
        # Concentrate the discretionary part of a finite city campaign on the
        # busiest opportunities, repricing both sides before today's actions.
        top = np.argsort(-value.ravel(), kind="stable")[:5]
        push = np.zeros(18)
        push[top] = 1
        push = push.reshape(3, 3, 2)
        terms = np.zeros((3, 3, 4), int)
        terms[:, :, ::2] = np.rint(95 + np.minimum(value * 89, 238) + 56 * push)
        terms[:, :, 1::2] = np.rint(260 + np.minimum(355 * value, 540) + 650 * push)
        daily = self.rival_purse * 4 // max(1, ROUNDS - self.day)
        terms = authorize(terms, min(self.rival_purse, daily))
        terms[:, :, ::2][terms[:, :, 1::2] == 0] = 0
        return terms

    def driver_weights(self, bonus, eligible, draws):
        # Pay and idle time are discounted by individual driver and platform.
        # Occasional users retain a prior until they have worked several windows.
        hours = self.duties.values.reshape(2, DRIVERS)
        pay = self.wages.values.reshape(2, DRIVERS)
        dry = self.unpaid.values.reshape(2, DRIVERS)
        net = (pay - 1200 * hours - dry) / (2.0 + hours)
        self.earning = net * 1.45
        weights = super().driver_weights(bonus, eligible, draws)
        availability = self.supply[self.day, self.slot, self.location]
        return weights * availability

    def clear(self, s, day, draws, terms, next_terms, weak):
        self.day, self.slot = day, s
        cells, ledger = super().clear(s, day, draws, terms, next_terms, weak)
        state = unpacked(ledger["state_u16"], "<u2").astype(int)
        start = state & 3
        app = ((state >> 4) & 3) - 1
        prev = ((state >> 6) & 3) - 1
        duty = np.arange(2)[:, None] == app
        trips = ((state >> 11) & 1) * duty
        amount = terms[:, start, 2] * ((state >> 10) & 1)
        deadhead = ((state & 256) == 0) & (start != self.location)
        idle_cost = (1 - trips) * duty * (165 + self.commute * deadhead)
        for memory, value in (
            (self.wages, trips * (DRIVER_BASE + amount)),
            (self.duties, duty.astype(int)),
            (self.unpaid, idle_cost),
        ):
            memory.decay()
            memory.add(value.ravel())
        # A competitor notices offers across its local panel, but not our
        # private payout or dispatch data. A large headline on a handful of
        # contacts has little visibility, and neither quote nor reach can
        # substitute for the other once its own saturation point is reached.
        reach = np.minimum(1.0, terms[0, :, 1::2] / 1000)
        self.last_prices[s] = reach * np.minimum(500, terms[0, :, ::2])
        self.last_costs[s] = ledger["costs_fen"][1]
        for z, cell in enumerate(cells):
            cell["coupon_approved"] = int(terms[0, z, 1])
            cell["bonus_approved"] = int(terms[0, z, 3])
        ledger.update(
            approved_terms=terms[0].tolist(),
            observed_prices=self.last_prices[s].tolist(),
            switches=(duty & (prev >= 0) & (prev != app)).sum(1).tolist(),
            paid_to_drivers_fen=(trips * (DRIVER_BASE + amount)).sum(1).tolist(),
            lost_time_fen=idle_cost.sum(1).tolist(),
            supply=self.supply[day, s].tolist(),
            demand=self.wave[day, s].tolist(),
            pressure=self.pressure.values.reshape(3, 3, 2)[s].round(4).tolist(),
        )
        return cells, ledger


class Rules(earlier.Rules):
    def opening(self):
        data = super().opening()
        rng = sampling.stream(self.seed, "ride-v2-city-calendar")
        # Travel and work rosters move on different schedules. The first
        # handover precedes later citywide and local changes.
        general = rng.uniform(0.78, 1.31)
        base = np.asarray(data["demand"])
        base = 0.56 * base / base.mean()
        stage = [0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 3, 3, 3, 3]
        demand = base * rng.uniform(0.68, 1.35, (4, 3, 3))
        demand *= rng.uniform(0.80, 1.24, (4, 1, 3))
        demand *= rng.uniform(0.75, 1.25, (4, 1, 1))
        demand[1:] *= general
        supply = rng.uniform(0.70, 1.40, (4, 1, 1)) * rng.uniform(0.66, 1.42, (4, 3, 3))
        demand = demand[stage]
        supply = supply[[0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3]]
        ordinary = np.array(
            [
                original.WEEKEND_TRAVEL if d % 7 in (6, 0) else original.TRAVEL
                for d in range(ROUNDS + 1)
            ]
        )
        notices = np.asarray(data["notices"])
        weak = macro.BusinessCycle(data["cycle"])
        search = (demand / 0.56) * ordinary * (1 + 0.28 * (notices == 1) + 0.22 * (notices == 2))
        search *= rng.uniform(0.78, 1.22, search.shape)
        plans = np.zeros_like(notices)
        active = sum(m != 1 for m in data["driver_membership"])
        for d in range(1, ROUNDS + 1):
            if weak.state_at(d) == "weak":
                search[d] *= 0.81
            for s in range(3):
                density = np.array([[0.42, 0.32, 0.26], [0.30, 0.42, 0.28], [0.33, 0.38, 0.29]])[s]
                intent = density * rng.uniform(0.84, 1.16, 3) * 0.65 * supply[d, s] ** 0.65
                intent /= max(1, intent.sum())
                plans[d, s] = rng.multinomial(active, np.append(intent, max(0, 1 - intent.sum())))[
                    :3
                ]
        data.update(
            defence=round(float(rng.uniform(0.15, 0.72)), 8),
            driver_commute=rng.integers(175, 640, DRIVERS).tolist(),
            demand_wave=demand.round(8).tolist(),
            supply_wave=supply.round(8).tolist(),
            search_index=np.maximum(1, np.rint(search * 100)).astype(int).tolist(),
            driver_plans=plans.tolist(),
            driver_response=(np.array(data["driver_response"]) * 1.2).round(8).tolist(),
        )
        return data

    def initialize_calendar(self, conditions):
        data = conditions.get("handover", self.opening)
        self.queues = {"rider_deadlines": defaultdict(list)}
        self.cycle = macro.BusinessCycle(data["cycle"])
        self.panel = earlier.PassengerPanel(data["passenger_panel_state"])
        self.search_index = data["search_index"]
        self.driver_plans = data["driver_plans"]
        self.live = Books(data, self.panel)
        terms = np.stack((np.zeros((3, 3, 4), int), self.live.rival_terms()))
        self.cells = []
        history = {}
        for s, slot in enumerate(SLOTS):
            opening = self.panel.window(
                0, s, self.live.wave[0, s], self.live.notices[0, s], False, data["history"][s]
            )
            cells, history[slot] = self.live.clear(
                s, 0, opening, terms[:, s], terms[:, (s + 1) % 3], False
            )
            self.cells.append(cells)
            self.schedule(0, s, self.live.booked)
            self.schedule(1, s, self.live.booked)
        self.live.total = 0
        self.natural = deepcopy(self.live, {id(self.panel): self.panel})
        self.rival = [self.live.rival_terms(), self.natural.rival_terms()]
        original.verify_log(conditions, "handover_dispatch", history)
        original.verify_log(conditions, "opening_observation", self.view("operator"))

    def incentive_balance(self):
        account = self.accounts[0]
        return INCENTIVE_FUND - account.costs["coupon"] - account.costs["bonus"]

    def view(self, actor):
        observation = super().view(actor)
        observation["incentive_balance_fen"] = self.incentive_balance()
        for i, cell in enumerate(observation["board"]):
            s, z = divmod(i, 3)
            cell["search_index"] = self.search_index[self.day][s][z]
            cell["driver_plans"] = self.driver_plans[self.day][s][z]
        return observation

    def begin(self, action):
        super().begin(action)
        self.terms = authorize(self.terms, self.incentive_balance())

    def trade(self, venue, day):
        self.live.demand = self.live.wave[day]
        super().trade(venue, day)


@lru_cache(maxsize=1)
def definition():
    previous = earlier.definition()
    h = sha256(bytes.fromhex(previous.rules_hash) + Path(__file__).read_bytes())
    return replace(previous, id="ride_incentives_v2", version=VERSION, rules_hash=h.hexdigest())


class Session(earlier.Session):
    def __init__(self, seed, version=VERSION, *, checkpoint=None):
        if version != VERSION:
            raise ValueError(version)
        self.world = world.build_world(
            definition(), seed=seed, calendar_factory=Rules, checkpoint=checkpoint
        )
        self.definition_hash = sha256(
            bytes.fromhex(self.world.checkpoint().definition_hash) + str(seed).encode()
        ).hexdigest()
