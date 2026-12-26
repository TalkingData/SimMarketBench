"""Household service rules executed on the shared world's operating and clearing calendar."""
from collections import Counter
from copy import deepcopy
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path
from random import Random
import sys
from threading import RLock

from benchmarks import cleaning_finance_shared, cleaning_market_v39 as prior, episode_economic_cycle
from benchmarks.cleaning_market_v33 import MATERIAL
from benchmarks.cleaning_market_v39 import CHANNELS, CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, REGIONS, ROUNDS
from marketing_sim import calendar_market, world as worlds


VERSION = "3.9.1"


def _reports():
    return {region: Counter() for region in REGIONS}


class OperatingRules(prior.Session):
    def __init__(self, seed, *, scenario):
        super().__init__(seed, scenario=scenario)
        self.accounts = tuple(wallet.account for wallet in self.wallet)
        self.queues = {"appointments": self.reservations.pending, "aftersales": self.after, "vouchers": self.pending}
        self.current_report = _reports()

    def view(self, actor):
        if actor != "operator":
            raise ValueError("unknown operator")
        return self.observe()

    def begin(self, action):
        self.validate(action)
        if not action:
            action = self._empty_action()
        for region, plan in action.items():
            if not plan.get("audit", False):
                continue
            if not self.wallet[0].spend(18000, "research"):
                raise RuntimeError("validated research charge failed")
            rng = Random(f"{self.seed}/{region}/{self.day}/audit")
            reasons = {h: cause for when, h, cause in self.losses[region] if self.day - 6 <= when <= self.day}
            sample = rng.sample(sorted(reasons), min(80, len(reasons)))
            replies = Counter(reasons[h] for h in sample if rng.random() < (.48 if reasons[h] == "rival" else .68))
            self.audits.append(dict(region=region, published_day=self.day + 3, sampled=len(sample), reasons=dict(replies)))
        self.last = action

    def resolve(self, queue, item, day):
        if queue == "appointments":
            self._visit(item, day)
        elif queue == "aftersales":
            owner, region, _, channel, refunded = item
            score = self.trust[owner, region] * .995 + (-.07 if refunded else .006)
            self.trust[owner, region] = min(1, max(-1, score))
            if owner == 0:
                self.current_report[region][("refund_" if refunded else "kept_") + channel] += 1
        elif queue == "vouchers":
            self._redeem(item, day)
        else:
            raise ValueError("unknown obligation")

    def _visit(self, item, day):
        owner, region, household, service, channel, price, order, cost, source, wage, fee, draw = item
        self.active.remove((region, household))
        wallet = self.wallet[owner]
        if draw < .035:
            wallet.cancel(order)
            dispatch = min(cost, 1600 if source == "shared" else 1500)
            wallet.spend(dispatch, "no_show")
            if owner == 0:
                self.total["dispatch_" + source] += dispatch
            return
        refunded = draw < (.09 if source == "flex" else .065)
        wallet.complete(order, day, price, cost, refunded)
        self.after[day + 3].append((owner, region, household, channel, refunded))
        self._complete_devices(region, household, ("ac", "hood") if service == "home" else (service,))
        estate = self.property.get(region)
        if (not refunded and channel == "community" and estate and estate["owner"] == owner
                and day <= estate["until"] and self.homes[region][household][3] == estate["site"]):
            estate["completed"] += 1
        self.completed_jobs[owner] += 1
        customer = owner, region, household
        if not refunded:
            self.retained_jobs[owner] += 1
            self.paid_clients.add(customer)
        if customer not in self.known:
            self.known.add(customer)
            self.client_count[owner, region] += 1
        if owner == 0:
            report = self.current_report[region]
            report["completed_" + channel] += 1
            report["service_" + service] += 1
            report["jobs_" + source] += 1
            self.total["material_fen"] += MATERIAL[service]
            self.total["jobs_" + source] += 1
            self.total["piece_pay_" + source] += wage
            self.total["fees_" + channel] += fee

    def _complete_devices(self, region, household, devices):
        for device in devices:
            key = region, household, device
            if key in self.completed_devices or key not in self.windows:
                raise RuntimeError("duplicate service or device outside demand pool")
            self.completed_devices.add(key)

    def _redeem(self, item, day):
        owner, region, household, service, channel, price, expires, window = item
        self.active.remove((region, household))
        plans = (self.last[region], self.peer(region, day))
        accepted = self.schedule(owner, region, household, service, channel, price, day, day + 1, day + 3,
                                 plans[owner], plans[1 - owner], Random(f"{self.seed}/{region}/{household}/{day}/redeem"),
                                 self.current_report[region], window)
        if accepted:
            return
        if day < expires:
            self.pending[day + 1].append(item)
            self.active.add((region, household))
        else:
            self.trust[owner, region] = max(-1, self.trust[owner, region] - .035)
            if owner == 0:
                self.current_report[region]["expired_voucher"] += 1

    def trade(self, region, day):
        plans = self.last[region], self.peer(region, day)
        self.day_market(region, day, plans, self.current_report[region])

    def end_day(self, day):
        self.day = day

    def close_window(self):
        self.reports.append(self.current_report)
        self.current_report = _reports()
        self.t += 1

    def closing_report(self):
        if self.active or any(self.queues.values()):
            raise RuntimeError("unsettled obligations after clearing")
        accounts = [wallet.finish() for wallet in self.wallet]
        channels = Counter()
        for report in (*self.reports, self.current_report):
            for row in report.values():
                channels.update({k: v for k, v in row.items() if k != "rival_pay_signal"})
        if any(mask & self.external[k] for k, mask in self.shared_clean.items()):
            raise RuntimeError("double-booked shared technician")
        allocated = self.total["material_fen"] + sum(v for k, v in self.total.items() if k.startswith(("piece_pay_", "fees_")))
        if allocated != accounts[0]["costs_fen"].get("fulfillment", 0):
            raise RuntimeError("service-line cost allocation mismatch")
        recruiting = []
        for owner, wallet in enumerate(self.wallet):
            orders = [row for row in wallet.order_journal if row["order"] in self.recruiting_orders[owner]]
            kept = [row for row in orders if not row["refund_day"]]
            recruiting.append(dict(booked=len(self.recruiting_orders[owner]), completed=len(orders), kept=len(kept),
                                   receipts_fen=sum(row["price_fen"] for row in kept),
                                   costs_fen=sum(row["cost_fen"] for row in orders), recruiting_fen=self.recruiting_spend[owner]))
        return dict(
            operating_rounds=ROUNDS, clearing_rounds=CLEARING_ROUNDS, operating_gain_fen=accounts[0]["operating_gain_fen"],
            demand=dict(resident_households=sum(map(len, self.homes.values())), eligible_households=sum(self.participants.values()),
                        eligible_devices=len(self.windows), completed_devices=len(self.completed_devices),
                        completed_jobs=[self.completed_jobs[a] for a in (0, 1)], paid_jobs=[self.retained_jobs[a] for a in (0, 1)],
                        paid_households=[sum(a == brand for a, _, _ in self.paid_clients) for brand in (0, 1)],
                        market_paid_households=len({(r, h) for _, r, h in self.paid_clients}), same_device_repeats=0),
            accounts=accounts, channels=dict(channels), technicians=dict(self.total), property_recruiting=recruiting,
            shared_hours=dict(total_halfhours=4*3*8*OPERATING_DAYS,
                              other_halfhours=sum(m.bit_count() for (a, _, d, _), m in self.external.items() if a == 0 and d <= OPERATING_DAYS),
                              cleaning_halfhours=sum(m.bit_count() for (a, _, d, _), m in self.shared_clean.items() if a == 0 and d <= OPERATING_DAYS),
                              tail_cleaning_halfhours=sum(m.bit_count() for (a, _, d, _), m in self.shared_clean.items() if a == 0 and d > OPERATING_DAYS)),
            closing_day=self.day,
        )


@lru_cache(maxsize=None)
def definition(scenario):
    digest = sha256(scenario.encode())
    sources = [cls.__module__ for cls in OperatingRules.__mro__ if cls != object]
    modules = [sys.modules[name] for name in sources]
    modules.extend((cleaning_finance_shared, cleaning_finance_shared.legacy, episode_economic_cycle,
                    prior.auction, prior.media_allocation, prior.receivables, prior.reservations, calendar_market, worlds))
    for module in modules:
        digest.update(Path(module.__file__).read_bytes())
    return calendar_market.CalendarDefinition(
        "regional-cleaning", VERSION, (3, 4) * 26, CLEARING_ROUNDS, REGIONS,
        ("appointments", "aftersales", "vouchers"), digest.hexdigest(),
    )


class Session:
    def __init__(self, seed, version=VERSION, *, scenario="seeded", checkpoint=None):
        if version != VERSION:
            raise ValueError("unsupported cleaning market version")
        self._initialize(seed, definition(scenario), partial(OperatingRules, scenario=scenario), checkpoint)

    def _initialize(self, seed, definition, factory, checkpoint):
        self._definition = definition
        self._factory = factory
        self._lock = RLock()
        self.world = worlds.build_world(self._definition, seed=seed, checkpoint=checkpoint, calendar_factory=self._factory)
        fingerprint = bytes.fromhex(self.world.checkpoint().definition_hash)
        fingerprint += bytes.fromhex(self.world.market.rules.definition_hash)
        self.definition_hash = sha256(fingerprint).hexdigest()
        # An accepted opening plan already covers its entire multi-day window.
        # Publish the next participant opening when restoring an intrawindow checkpoint.
        if checkpoint is not None:
            while self.t < ROUNDS and not self.world.market.needs_inputs(self.day + 1):
                self.world.step(self.world.next_slot)

    @property
    def day(self):
        return self.world.market.period

    @property
    def t(self):
        return self.world.market.rules.t

    def observe(self):
        with self._lock:
            if self.t == ROUNDS:
                raise RuntimeError("finished")
            return self.world.view("operator")

    def step(self, action):
        with self._lock:
            if self.t == ROUNDS:
                raise RuntimeError("finished")
            self.world.market.rules.validate(action)
            checkpoint = self.world.checkpoint()
            window = self.t
            self.world.step(self.world.next_slot, inputs=action)
            try:
                while self.t == window:
                    self.world.step(self.world.next_slot)
            except Exception:
                # One submitted plan spans several independently committed world days.
                self.world = worlds.build_world(self._definition, checkpoint=checkpoint, calendar_factory=self._factory)
                raise
            return deepcopy(self.world.market.rules.reports[-1])

    def finish(self):
        with self._lock:
            if self.t != ROUNDS:
                raise RuntimeError("incomplete season")
            self.world.run()
            return self.world.market.rules.closing_report()
