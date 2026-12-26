import unittest

from evaluation.score import OPENING_YUAN, market_score, official_score, score


class GrowthWorldScoreTests(unittest.TestCase):
    def setUp(self):
        self.task = next(iter(OPENING_YUAN))
        self.plan = {t: {"a": list(range(10))} for t in OPENING_YUAN}
        self.results = {t: {"a": dict.fromkeys(range(10), 25 * c)}
                        for t, c in OPENING_YUAN.items()}

    def total(self):
        return official_score(self.plan, self.results, protocol_ok=True)

    def test_settlements(self):
        for t, c in OPENING_YUAN.items():
            self.assertEqual([market_score(t, i * 100 * c) for i in (-1, 0, 1)], [-50, 0, 50])
        self.assertEqual(score({t: [[300*c, -100*c]] for t, c in OPENING_YUAN.items()}), 12.5)
        self.assertEqual(self.total(), 20)

    def test_partial_and_whole_submission_failure(self):
        for row in self.results.values():
            row["a"][9] = "model_failure"
        self.assertEqual(self.total(), 8)
        for row in self.results.values():
            row["a"] = dict.fromkeys(range(10), "model_failure")
        self.assertEqual(self.total(), -100)

    def test_equal_market_weights_with_repeated_sessions(self):
        self.plan[self.task] = {"m1": [1, 2], "m2": [1]}
        self.results[self.task] = {"m1": {1: 0, 2: "model_failure"}, "m2": {1: 0}}
        self.assertEqual(self.total(), (19 * 20 - 25) / 20)

    def test_pending_blocks_and_replacement_restores(self):
        for value in ("system_failure", "pending", "invalid", None, False, -1e11):
            self.results[self.task]["a"][0] = value
            with self.assertRaises(ValueError):
                self.total()
        self.results[self.task]["a"][0] = 25 * OPENING_YUAN[self.task]
        self.assertEqual(self.total(), 20)

    def test_eligibility(self):
        with self.assertRaises(ValueError):
            official_score(self.plan, self.results, protocol_ok=False)
        row = self.results[self.task]["a"]
        row[11] = row.pop(0)
        with self.assertRaises(ValueError):
            self.total()
        del self.results[self.task]
        with self.assertRaises(ValueError):
            self.total()
