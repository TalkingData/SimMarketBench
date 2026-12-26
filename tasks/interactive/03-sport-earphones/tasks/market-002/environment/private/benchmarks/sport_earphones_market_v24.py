"""Independent media rate cards, audience quality, and substitute campaigns."""
from hashlib import sha256
from pathlib import Path

import numpy as np

from benchmarks import sport_earphones_market_v21 as prior
from benchmarks.sport_earphones_market_v21 import (
    ATTRIBUTION_DAYS, BUDGET, CHANNELS, CLEARING_ROUNDS, DAILY_LIMIT, INBOUND,
    INDUSTRY_BUDGET, InvalidAction, OPERATING_DAYS, ORGANIC, POPULATION, ROUNDS,
    SEGMENTS, STOCK, STUDY_FEE,
)
from marketing_sim.sampling import stream

VERSION = "2.4.0"


class Session(prior.Session):
    def __init__(self, seed, version=VERSION):
        if version != VERSION:
            raise ValueError("unsupported sport-earphone market")
        super().__init__(seed)

        rate_cards = stream(seed, "earphones-v24-rate-cards")
        normal = (
            np.array([1800, 1400, 1120])
            * rate_cards.uniform(.79, 1.20, 3)
            * rate_cards.uniform(.84, 1.16, (4, 3))
        )
        clearance = rate_cards.random((4, 3)) < .39
        self.reserve_fen[:4] = np.rint(normal * np.where(clearance, .45, 1)).astype(int)
        self.media_volume[:4] = np.rint(self.media_volume[:4]
                                        * np.where(clearance, 1.22, 1)).astype(int)

        audience = stream(seed, "earphones-v24-audience")
        # A channel's contracted inventory shifts with the weekly audience mix.
        # The mix holds long enough for campaign receipts to inform later buys.
        self.audience_quality = audience.choice(
            [.16, .58, 1.55], size=(4, 3), p=(.47, .33, .20))
        target = np.array([0, 2, 1])
        self.response[:4] *= self.audience_quality[:, :, None]
        self.response[:4, np.arange(3), target] *= np.array([1.42, 1.40, 1.48])
        # Carry the last selling week's audience into the unpaid purchase tail.
        self.response[4] = self.response[3]

        retail = stream(seed, "earphones-v24-substitute-campaigns")
        promotion = retail.random((4, 3)) < .37
        extra_stock = promotion * retail.integers(900, 3000, (4, 3))
        self.shipments[1:4] += extra_stock[1:]
        self.discounts[:4] += promotion * retail.integers(35, 145, (4, 3))
        self.assortment_fit[:4] *= np.where(promotion[:, None, :], 1.15, 1)
        for path in (self.actual, self.organic):
            path.industry.supply += extra_stock[0]
            path.industry.received += extra_stock[0]
            for stats in path.by_channel.values():
                stats["detail_visits"] = 0
        self.definition_hash = sha256(Path(__file__).read_bytes()
                                      + bytes.fromhex(self.definition_hash)).hexdigest()

    def _market(self, b, d):
        view = super()._market(b, d)
        week = (d - 1) // 7
        rng = stream(self.seed, "earphones-v24-purchase-panel", d)
        # Respondents see a sample creative. Their declared consideration is
        # distinct from the composition of the delivered audience.
        target = np.array([0, 2, 1])
        rate = .22 + .08 * (np.arange(3) == target[:, None])
        rate = np.clip(rate + (self.heat[week] - 100) * .001, .05, .80)
        view["purchase_panel"] = {
            channel: {
                segment: dict(sample=48, receptive=int(rng.binomial(48, rate[i, j])))
                for j, segment in enumerate(SEGMENTS)
            }
            for i, channel in enumerate(CHANNELS)
        }
        return view

    def _deliver(self, b, act, d, idx, noise, competition):
        activity = super()._deliver(b, act, d, idx, noise, competition)
        week = (d - 1) // 7
        rng = stream(self.seed, "earphones-v24-detail-visits", d)
        draws = rng.random((3, len(idx)))
        segment = self.segment[idx]
        for i, channel in enumerate(CHANNELS):
            focus = self._channel_focus(act, channel)
            delivery = b.last_touch[i, idx] == d
            affinity = .45 + .25 * (segment == focus) + .40 * self.curious[idx]
            visit_rate = .027 + .16 * self.audience_quality[week, i] * affinity
            detail_visits = np.count_nonzero(delivery & (draws[i] < visit_rate))
            b.by_channel[channel]["detail_visits"] += int(detail_visits)
        return activity
