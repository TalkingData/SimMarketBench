"""Publish actual placement offers and use direct spending authorizations."""
from benchmarks import cleaning_market_v38 as prior
from benchmarks.cleaning_market_v38 import (
    CHANNELS, CLEARING_ROUNDS, InvalidAction, OPERATING_DAYS, REGIONS, ROUNDS,
)
from benchmarks.episode_economic_cycle import market_fingerprint

VERSION = "3.8.1"
COMMUNITY_LOCAL_REACH = 110
COMMUNITY_UNIT_FEN = 200
CRM_UNIT_FEN = 150


class Session(prior.Session):
    separate_recruitment = True

    def __init__(self, seed, version=VERSION, *, scenario="seeded"):
        if version != VERSION:
            raise ValueError("unsupported cleaning market version")
        super().__init__(seed, scenario=scenario)
        self.definition_hash = market_fingerprint(self, __file__)

    def observe(self):
        view = super().observe()
        period = (view["day"] - 1) // 14
        for region, local in view["regions"].items():
            local["ad_offers"] = {
                channel: dict(floor_cpm_fen=floor, daily_impressions=inventory)
                for channel, (floor, inventory, _) in self.publisher[region, period].items()
            }
            local["ad_offers"].update(
                community=dict(daily_max_fen=COMMUNITY_LOCAL_REACH * COMMUNITY_UNIT_FEN),
                crm=dict(daily_max_fen=CRM_UNIT_FEN * self.client_count[0, region]),
            )
        return view

    def local_channel_spend(self, owner, region, day, channel, authorization):
        if owner != 0:
            return super().local_channel_spend(owner, region, day, channel, authorization)
        supply_fen = (COMMUNITY_LOCAL_REACH * COMMUNITY_UNIT_FEN if channel == "community"
                      else CRM_UNIT_FEN * self.client_count[owner, region])
        return min(authorization, supply_fen, self.ad_left[owner], self.wallet[owner].available_fen)
