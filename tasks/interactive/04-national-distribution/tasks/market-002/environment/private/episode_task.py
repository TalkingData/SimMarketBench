"""Adapt the weekly Nanchuang market to the common episode protocol."""

from tasks.nanchuang_session import InvalidAction, Session as WeeklySession
from worlds.nanchuang import COMMITMENT_VERSION, OPERATING_WEEKS
from worlds.nanchuang_dynamic import DYNAMIC_CLEARING_WEEKS

VERSION = COMMITMENT_VERSION
ROUNDS = OPERATING_WEEKS
CLEARING_ROUNDS = DYNAMIC_CLEARING_WEEKS
OPERATING_DAYS = None  # The protocol measures operating and clearing periods in weeks.


class Session(WeeklySession):
    def __init__(self, seed, *, version=VERSION, checkpoint=None):
        if version != VERSION:
            raise ValueError("unsupported Nanchuang episode version")
        super().__init__(seed, version=version, checkpoint=checkpoint)
        self.definition_hash = self.world.checkpoint().definition_hash

    def observe(self):
        view = super().observe()
        return dict(view, round=view["week"], rounds=view["weeks"])

    def finish(self):
        result = super().finish()
        return dict(result, operating_rounds=result["operating_weeks"], clearing_rounds=result["clearing_weeks"])
