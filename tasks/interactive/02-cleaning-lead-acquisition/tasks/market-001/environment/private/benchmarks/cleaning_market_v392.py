"""District service terms on the shared calendar, dated demand and resource awards."""
from dataclasses import replace
from functools import lru_cache, partial
from hashlib import sha256
from pathlib import Path
from random import Random

from benchmarks import cleaning_market_v391 as prior
from benchmarks.cleaning_market_v391 import CHANNELS, CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, REGIONS, ROUNDS
from marketing_sim import dated_demand, macro, ranked_checkout, reservations, sampling

VERSION = "3.9.2"


class OperatingRules(prior.OperatingRules):
    calendar_conditions = None

    def __init__(self, seed, *, scenario):
        super().__init__(seed, scenario=scenario)
        self.demand = dated_demand.DatedDemand(self.windows)
        self.completed_devices = self.demand.completed

    def due(self, region, household, device, day):
        return self.demand.eligible((region, household, device), day)

    def _complete_devices(self, region, household, devices):
        self.demand.fulfill((region, household, device) for device in devices)

    def peer(self, region, day):
        policy = super().peer
        if self.calendar_conditions is None:
            return policy(region, day)
        return self.calendar_conditions.get(f"peer/{region}/{day}", lambda: policy(region, day))

    def signal(self, region, day):
        signal = super().signal
        if self.calendar_conditions is None:
            return signal(region, day)
        return self.calendar_conditions.get(f"demand/{region}/{day}", lambda: signal(region, day))

    def contract(self, region, day, own, peer):
        rng = Random(f"{self.seed}/{region}/{day}/supply")
        length = min(28, OPERATING_DAYS + 15 - day)
        wants = (own["staff"], (int(self.rival_load[region] > 1.5), int(self.rival_load[region] > .8), peer["pay"]))
        counts = [[0, 0], [0, 0]]
        facts = self.calendar_conditions
        for column, (source, maximum) in enumerate((("core", 3), ("partner", 2))):
            prefix = f"labor/{region}/{source}"
            supply = facts.get(prefix + "/count", lambda: rng.randint(1, maximum))
            for worker in range(supply):
                previous = self.district.get((region, day - 1, source, worker))
                bids = []
                for owner, request in enumerate(wants):
                    fee = ((16500 + 2200 * request[2]) if column == 0 else (14000 + 4000 * request[2])) * length
                    if counts[owner][column] >= request[column] or self.wallet[owner].available_fen < fee:
                        continue
                    if column == 0:
                        noise = facts.get(f"{prefix}/{worker}/{owner}", lambda: rng.uniform(0, 1.8))
                        score = .8 * (previous == owner) + request[2] + noise
                    else:
                        noise = facts.get(f"{prefix}/{worker}/{owner}", lambda: rng.random() * 2)
                        score = request[2] + noise + self.trust[owner, region] * .15
                    bids.append((owner, score, fee))
                dates = ((region, date, source, worker) for date in range(day, day + length))
                winner = reservations.award_exclusive_term(
                    self.district, dates, bids, lambda owner, fee: self.wallet[owner].spend(fee, source + "_guarantee"))
                if winner is not None:
                    counts[winner][column] += 1
        for owner, count in enumerate(counts):
            self.staff[owner, region] = count


@lru_cache(maxsize=None)
def definition(scenario):
    base = prior.definition(scenario)
    digest = sha256(bytes.fromhex(base.rules_hash))
    for path in (__file__, dated_demand.__file__, macro.__file__, ranked_checkout.__file__, sampling.__file__):
        digest.update(Path(path).read_bytes())
    return replace(base, version=VERSION, rules_hash=digest.hexdigest())


class Session(prior.Session):
    def __init__(self, seed, version=VERSION, *, scenario="seeded", checkpoint=None):
        if version != VERSION:
            raise ValueError("unsupported cleaning market version")
        self._initialize(seed, definition(scenario), partial(OperatingRules, scenario=scenario), checkpoint)
