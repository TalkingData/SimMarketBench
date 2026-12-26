"""Project shopper survey responses into the V3.3 market's public observations."""
import numpy as np

from benchmarks import nut_gifting_v33_market as previous
from marketing_sim import sampling

VERSION = previous.VERSION
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = previous.ROUNDS, previous.OPERATING_DAYS, previous.CLEARING_ROUNDS
InvalidAction = previous.InvalidAction
retail = previous.retail
PANEL_SIZE = 640


def reported_dates(dates, members, day, rng):
    """Generate dates buyers mention in a survey from tentative purchase preferences."""
    intended = dates[members]
    responses = intended + rng.integers(-2, 3, len(members))
    reports_plan = (intended < 1000) & (rng.random(len(members)) < .84)
    # Some respondents express an intention that never materializes in this market.
    mentions_tentative_plan = rng.random(len(members)) < .018
    tentative = day + rng.integers(0, 10, len(members))
    return np.where(reports_plan, responses, np.where(mentions_tentative_plan, tentative, 1000))


class Session(previous.Session):
    def observe(self):
        view = super().observe()
        day = view["day"]
        rng = sampling.stream(self.seed, "nut-enquiry-panel-v34", day)
        members = rng.choice(retail.N, PANEL_SIZE, replace=False)
        gifts = reported_dates(self.gift_date, members, day, rng)
        routine = reported_dates(self.routine, members, day, rng)
        gift_near = int(np.count_nonzero((gifts >= max(1, day - 2)) & (gifts <= min(retail.HOLIDAY - 1, day + 3))))
        gift_ahead = int(np.count_nonzero((gifts >= day + 3) & (gifts <= min(retail.HOLIDAY - 1, day + 8))))
        routine_ahead = int(np.count_nonzero((routine >= day + 3) & (routine <= min(retail.SHOP_END, day + 8))))
        scale = retail.N / (PANEL_SIZE * 20)
        view["market"].update(
            gift_interest_index=round(gift_near * scale),
            gift_pipeline_index=round(gift_ahead * scale),
            routine_pipeline_index=round(routine_ahead * scale),
            household_panel=dict(survey_day=day, respondents=PANEL_SIZE, gift_recent=gift_near,
                                 gift_tentative=gift_ahead, routine_tentative=routine_ahead),
        )
        return view
