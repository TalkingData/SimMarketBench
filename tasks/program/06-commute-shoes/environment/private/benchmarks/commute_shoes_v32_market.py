"""Publish recent inquiry purposes while retaining the V3.1 footwear economy."""
import numpy as np

from benchmarks import commute_shoes_v31_market as previous
from marketing_sim import sampling

VERSION = previous.VERSION
ROUNDS, OPERATING_DAYS, CLEARING_ROUNDS = previous.ROUNDS, previous.OPERATING_DAYS, previous.CLEARING_ROUNDS
InvalidAction = previous.InvalidAction
GROUP, PAGES = previous.GROUP, previous.PAGES


class Session(previous.Session):
    def _enquiry_responses(self, day, size):
        return sampling.stream(self.seed, "shoe-inquiry-purpose-v32", day).random(size)

    def observe(self):
        view = super().observe()
        day = view["day"]
        del view["discovery"]["creative_hint"]

        sample = self._enquiry_sample(day)
        group = self.group[sample]
        weights = np.column_stack((
            1.0 + .48 * self.uncertain[sample] + .30 * self.wide[sample],
            1.0 + .54 * self.long_walk[sample] + .18 * (group == 0),
            1.0 + .50 * (group == 2),
        ))
        weights[np.arange(len(sample)), self.creative_need[(day - 1) // 7, group]] += .69
        responses = self._enquiry_responses(day, len(sample))
        cumulative = np.cumsum(weights, axis=1)
        answer = np.sum(responses[:, None] * cumulative[:, -1:] >= cumulative[:, :2], axis=1)
        counts = np.bincount(group * 3 + answer, minlength=9).reshape(3, 3)
        view["channel"]["inquiry_purpose"] = {
            label: dict(sample=int(row.sum()), fit_questions=int(row[0]),
                        wear_questions=int(row[1]), style_questions=int(row[2]))
            for label, row in zip(GROUP, counts)
        }
        return view
