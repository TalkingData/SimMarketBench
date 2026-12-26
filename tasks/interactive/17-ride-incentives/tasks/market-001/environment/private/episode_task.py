"""Two-sided local campaigns with rotating rival coverage and contested drivers."""
from collections import defaultdict
from copy import deepcopy
from dataclasses import replace
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import ride_incentives_v2_market as prior
from benchmarks.ride_incentives_v2_market import (
    CLEARING_PERIOD_UNIT, CLEARING_ROUNDS, DRIVERS, DRIVER_BASE, FARE, INCENTIVE_FUND,
    LAG, N, OPENING, OPERATING_DAYS, PANEL, PROJECT_FEE, ROUNDS, SERVICE, SLOTS, TARIFF,
    ZONES, InvalidAction, authorize, decode_dispatch, earlier, original, packed, tape, unpacked,
)
from marketing_sim import macro, sampling, world

VERSION = "3.0.0"


class Books(prior.Books):
    def __init__(self, data, panel):
        super().__init__(data, panel)
        self.schedule = np.asarray(data["rival_schedule"])
        self.attrition = np.zeros((3, 3))

    def rival_terms(self):
        terms = super().rival_terms()
        if not self.rival_purse:
            return terms
        # The other operator moves its local field team to one zone per window.
        # It can use its own losses and yesterday's sampled offers, not our action.
        plan = self.schedule[min(self.day+1, ROUNDS)]
        pressure = self.pressure.values.reshape(3, 3, 2)
        priority = plan + .38*pressure[:, :, 1] + .5*self.attrition
        focus = priority == priority.max(axis=1, keepdims=True)
        terms[:, :, 2] = np.where(focus, 145 + terms[:, :, 2]//2, 55 + terms[:, :, 2]//3)
        terms[:, :, 3] = np.where(focus, 1150 + terms[:, :, 3]//2, 180 + terms[:, :, 3]//3)
        # Rider campaigns use the same local promotion team as driver recruitment.
        terms[:, :, 0] += np.where(focus, 32, 0)
        terms[:, :, 1] += np.where(focus, 430, 0)
        ceiling = self.rival_purse * 4 // max(1, ROUNDS - self.day)
        terms = authorize(terms, min(self.rival_purse, ceiling))
        terms[:, :, ::2][terms[:, :, 1::2] == 0] = 0
        return terms

    def driver_weights(self, bonus, eligible, draws):
        weights = super().driver_weights(bonus, eligible, draws)
        # Drivers can compare offers from apps they use. Preserve the online
        # propensity after the base response and reallocate only the app odds.
        offers = bonus[:, self.location] * eligible
        diff = (offers[0] - offers[1]) / (1350 + self.switch_cost)
        shift = np.exp(np.clip(diff, -1., 1.))
        total = weights.sum(axis=0)
        weights[0] *= shift
        weights[1] /= shift
        return weights * (total / weights.sum(axis=0))

    def clear(self, s, day, draws, terms, next_terms, weak):
        before = self.prior[1, s, :, 1].copy()
        cells, ledger = super().clear(s, day, draws, terms, next_terms, weak)
        lost = np.maximum(before - self.prior[1, s, :, 1], 0)
        self.attrition[s] = lost / (180 + before)
        ledger["rival_online_drop"] = lost.tolist()
        return cells, ledger


class Rules(prior.Rules):
    def opening(self):
        data = super().opening()
        # Reduce the absolute response now that relative offer
        # comparisons have a separate effect on platform choice.
        data["driver_response"] = (np.asarray(data["driver_response"])/1.35).round(8).tolist()
        team = sampling.stream(self.seed, "ride-v3-rotation")
        data["rival_schedule"] = team.uniform(0, 1, (8, 3, 3))[np.arange(ROUNDS+1)//2].round(6).tolist()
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


@lru_cache(maxsize=1)
def definition():
    previous = prior.definition()
    h = sha256(bytes.fromhex(previous.rules_hash) + Path(__file__).read_bytes())
    return replace(previous, id="ride_incentives_v3", version=VERSION, rules_hash=h.hexdigest())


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
