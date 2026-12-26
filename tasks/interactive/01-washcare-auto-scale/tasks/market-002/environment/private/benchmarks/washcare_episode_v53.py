"""Washcare acquisition with partner media rates driven by competing category campaigns."""
from collections import Counter
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from benchmarks import washcare_episode_v51 as v51
from benchmarks import washcare_episode_v52 as v52
from benchmarks.washcare_episode_v52 import v4, partner, organic_action, InvalidAction
from marketing_sim.sampling import stream

VERSION = "5.3.0"
ROUNDS, CLEARING_ROUNDS = v52.ROUNDS, v52.CLEARING_ROUNDS


class Session(v52.ConsumerMarket):
    world_version = VERSION
    rules_revision = None

    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported washcare version")
        v51.ConsumerMarket.__init__(self, seed)
        sizes, days = partner.calendar(seed)
        rng = stream(seed, "washcare-v53-specialty-media-price")
        # Specialist repair placements are priced against regional salon and brand buying.
        # Broader daily/travel placements retain independently quoted inventory.
        premium_pressure = rng.lognormal(1.30, .72)
        clinic_scene = str(rng.choice(("care", "portable")))
        clinic_start = int(rng.integers(18, 22))
        sizes[clinic_scene] *= 2
        self.partner_days = []
        for day, lanes in enumerate(days):
            repair = lanes["ritual"]
            # Short editorial inventory releases can still clear at the old price.
            price_factor = 1 if day % 7 < 3 and repair.fit > .68 else max(.75, premium_pressure)
            updated = {**lanes, "ritual": replace(repair, unit=round(repair.unit * price_factor))}
            if day >= clinic_start:
                # A community trial recruits buyers for one practical routine. The
                # partner sells a larger, time-limited block to recover its costs.
                quote = lanes[clinic_scene]
                updated[clinic_scene] = replace(
                    quote, unit=round(140 + .10 * quote.unit), capacity=4 * quote.capacity,
                    fit=.88 + .10 * quote.fit, brand=.06 + .10 * quote.brand,
                    declared=.36 + .55 * quote.declared, arriving=.19 if day >= 26 else .105,
                    competing=.52 + .22 * quote.competing,
                )
            self.partner_days.append(updated)
        base = v4.market_v4.definition(self.days, seed)
        definition = replace(partner.extend(base, sizes, self.partner_days), version=self.world_version,
                             rules_revision=self.rules_revision)
        self.world_definition = definition
        self.world = v4.build_world(definition, seed=seed)
        self.days = [
            replace(day, prices={**day.prices, partner.CHANNEL: {scene: lane.unit for scene, lane in lanes.items()}})
            for day, lanes in zip(self.days, self.partner_days, strict=True)
        ]
        self.rival = v52.PartnerRival(seed, definition.populations)
        self.partner_order_ids = set()
        self.partner_spend = Counter()
        fingerprint = sha256(bytes.fromhex(self.definition_hash) + self.world.checkpoint().definition_hash.encode())
        for file in (__file__, v52.__file__, partner.__file__):
            fingerprint.update(sha256(Path(file).read_bytes()).digest())
        self.definition_hash = fingerprint.hexdigest()
        self.paired_result = None

    def finish(self):
        if self.paired_result is None:
            actual = v52.ConsumerMarket.finish(self)
            natural = Session(self.seed)
            for _ in range(ROUNDS):
                natural.step(organic_action())
            organic = v52.ConsumerMarket.finish(natural)
            if natural.definition_hash != self.definition_hash or organic["reconciliation"]["marketing_spend_fen"]:
                raise RuntimeError("invalid natural market")
            self.paired_result = dict(operating_rounds=ROUNDS, clearing_rounds=CLEARING_ROUNDS,
                                      closing_day=ROUNDS+CLEARING_ROUNDS,
                                      operating_gain_fen=actual["operating_gain_fen"]-organic["operating_gain_fen"],
                                      actual=actual, organic=organic)
        return deepcopy(self.paired_result)
