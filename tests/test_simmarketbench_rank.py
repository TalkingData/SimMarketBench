"""Synthetic controller fixtures only. No model run or publication is implied."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from evaluation.rank import capture, digest, freeze, rank, read, template
from evaluation.score import OPENING_YUAN

TASK = next(iter(OPENING_YUAN))


def ruling(status):
    return dict(status=status, reason="test ruling", evidence="test log")


class RankingTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.configure()

    def configure(self, mode="program", models=("test",), attempts=1):
        tasks = {t: dict(task_id=t, task_version="1", world_version="world", rounds=3,
                         clearing_rounds=2, manifest_sha256="manifest", C_yuan=c, seeds=list(range(10)))
                 for t, c in OPENING_YUAN.items()}
        self.plan = dict(protocol="0.5", mode=mode, engineering_only=False, models=models,
                         attempts=attempts, max_retries=1, tasks=tasks)
        self.review = template(self.plan, "test")
        for name, item in self.review["entries"].items():
            for batch in item["batches"]:
                t = batch["task"]
                data = dict(mode=mode+"-batch", planned_seeds=10, valid_seeds=10, invalid_seeds=0,
                            completed_seeds=10, results=[], status="ok", test_id=[name,t,batch["attempt"]])
                if mode == "program":
                    data.update(strategy_sha256="a"*64, seeds=list(range(10)), world_version="world")
                else:
                    data.update(task_id=t, task_version="1", decision_kind="model", engineering_only=False)
                for seed in range(10):
                    gain = 25 * OPENING_YUAN[t]
                    row = dict(status="ok", world_version="world", seed=seed, operating_gain_fen=gain,
                               definition_hash=f"{t}-{seed}",
                               settlement=dict(operating_gain_fen=gain), completed_rounds=3,
                               operating_rounds=3, clearing_rounds=2)
                    if mode == "program":
                        row.update(mode="submission", strategy_sha256=data["strategy_sha256"])
                    else:
                        row.update(mode="interactive", decision_kind="model")
                    data["results"].append(row)
                f = self.base / f'{name}-{t}-{batch["attempt"]}.json'
                f.write_text(json.dumps(data))
                batch["sources"][0]["path"] = f.name
                batch["manifest_sha256"] = "manifest"
        capture(self.review, self.base)
        for item in self.review["entries"].values():
            item.update(protocol_ok=True, reviewer="test")
        self.entry = self.review["entries"][models[0]]
        self.batch = self.entry["batches"][0]
        self.source = self.batch["sources"][0]
        self.file = self.base / self.source["path"]
        self.raw = read(self.file)

    def refresh(self):
        self.file.write_text(json.dumps(self.raw))
        self.source["sha256"] = digest(self.file)

    def result(self):
        return rank(self.plan, self.review, self.base)

    def blocked(self):
        result = self.result()
        self.assertFalse(result["leaderboard"])
        self.assertEqual(result["entrants"]["test"]["status"], "blocked")

    def test_partial_failure_uses_positions_and_never_invalid_reward(self):
        self.raw.update(status="invalid", invalid_seeds=1, valid_seeds=9, reward_yuan="-1000000000.00")
        self.raw["results"][0] = dict(status="invalid", seed=0)
        self.refresh()
        self.blocked()
        self.source["decisions"]["0"] = ruling("model_failure")
        result = self.result()
        self.assertEqual(result["entrants"]["test"]["tasks"][TASK]["score"], 8)
        self.assertEqual(result["leaderboard"][0]["score"], 19.4)
        self.assertEqual(result["leaderboard"][0]["profitable_rate"], 1)

    def test_rank_exact_ties_exclusions_and_all_failed(self):
        self.configure(models=("first", "tie", "last", "missing", "excluded"))
        e = self.review["entries"]
        e["excluded"]["protocol_ok"] = False
        e["missing"]["batches"].pop()
        for b in e["last"]["batches"]:
            b["sources"] = [dict(no_submission=True, decisions={str(i): ruling("model_failure") for i in range(10)})]
        out = self.result()
        self.assertEqual([r["rank"] for r in out["leaderboard"]], [1,1,3])
        self.assertEqual(out["leaderboard"][2]["score"], -100)
        self.assertIsNone(out["leaderboard"][2]["profitable_rate"])
        self.assertEqual(out["entrants"]["missing"]["status"], "blocked")
        self.assertEqual(out["entrants"]["excluded"]["status"], "excluded")

    def test_retry_only_replaces_failed_seed_with_same_program(self):
        original = self.file.read_bytes()
        self.raw.update(status="verifier_error", valid_seeds=9, completed_seeds=9)
        self.raw["results"][5] = dict(seed=5, status="verifier_error")
        self.refresh()
        self.source["decisions"]["5"] = ruling("model_failure")
        self.blocked()
        self.source["decisions"]["5"] = ruling("system_failure")
        self.blocked()
        retry = self.base / "retry.json"
        retry.write_bytes(original)
        self.batch["sources"].append(dict(path=retry.name, sha256=digest(retry)))
        result = self.result()
        self.assertEqual(result["leaderboard"][0]["score"], 20)
        self.assertEqual(len(result["entrants"]["test"]["audit"]), 201)
        retry.write_bytes(original.replace(b"a"*64,b"b"*64))
        self.batch["sources"][-1]["sha256"] = digest(retry)
        self.blocked()

    def test_no_selective_retry(self):
        self.source["decisions"]["5"] = ruling("system_failure")
        self.blocked()

    def test_reject_replay_or_wrong_manifest(self):
        self.batch["manifest_sha256"] = "old"
        self.blocked()
        self.batch["manifest_sha256"] = "manifest"
        self.raw["results"][1]["mode"] = "replay"
        self.refresh()
        self.blocked()

    def test_interactive_repeated_sessions_and_wrong_provenance(self):
        self.configure("interactive", attempts=2)
        self.raw.update(status="invalid", valid_seeds=9, invalid_seeds=1)
        self.raw["results"][8] = dict(seed=8, status="invalid")
        self.source["decisions"]["8"] = ruling("model_failure")
        self.refresh()
        self.assertEqual(self.result()["leaderboard"][0]["score"], 19.7)
        self.raw["decision_kind"] = "oracle"
        self.refresh()
        self.blocked()

    def test_controller_fault_blocks_even_if_all_rows_ok(self):
        self.configure("interactive")
        self.raw.update(status="verifier_error", harbor_returncode=1)
        self.refresh()
        self.blocked()

    def test_changed_evidence_and_duplicate_seed(self):
        self.file.write_text("changed")
        self.blocked()
        self.raw["results"][0]["seed"] = 1
        self.refresh()
        self.blocked()

    def test_no_silent_overwrite(self):
        self.file.write_text('{"test":1,"test":2}')
        with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
            read(self.file)
        self.entry["batches"].append(self.batch)
        with self.assertRaisesRegex(ValueError, "duplicate raw evidence"):
            self.result()

    def test_model_smoke_runs_stay_out_of_leaderboard(self):
        for mode in ("program", "interactive"):
            with self.subTest(mode=mode):
                self.configure(mode)
                self.plan["engineering_only"] = True
                result = self.result()
                self.assertEqual(result["leaderboard"], [])
                self.assertEqual(result["engineering_results"][0]["score"], 20)

    def test_engineering_not_ranked(self):
        self.raw["engineering_only"] = True
        self.refresh()
        self.blocked()
        with self.assertRaisesRegex(ValueError, "public sample seeds"):
            freeze(Path(__file__).resolve().parents[1]/"tasks","program",["test"],1,0,False)


    def test_mismatched_market_is_not_comparable(self):
        self.configure(models=("first", "second"))
        self.raw["results"][0]["definition_hash"] = "other"
        self.refresh()
        with self.assertRaisesRegex(ValueError, "inconsistent market"):
            self.result()

    def test_ranking_precedes_display_rounding(self):
        self.configure(models=("first", "second"))
        row = self.raw["results"][0]
        row["operating_gain_fen"] -= 1
        row["settlement"]["operating_gain_fen"] -= 1
        self.refresh()
        board = self.result()["leaderboard"]
        self.assertEqual([r["model"] for r in board], ["second", "first"])
        self.assertEqual([r["rank"] for r in board], [1, 2])
        self.assertEqual([r["display_score"] for r in board], ["20.00", "20.00"])

    def test_cli_rank_and_audit_with_mixed_eligibility(self):
        import subprocess
        import sys

        self.configure(models=("ok", "waiting", "failed"))
        self.review["entries"]["waiting"]["protocol_ok"] = None
        batch = self.review["entries"]["failed"]["batches"][0]
        batch["sources"] = [dict(no_submission=True, decisions={str(i): ruling("model_failure") for i in range(10)})]
        plan = self.base / "plan.json"
        plan.write_text(json.dumps(self.plan))
        review = self.base / "review.json"
        self.review["plan_sha256"] = digest(plan)
        review.write_text(json.dumps(self.review))
        output = self.base / "result.json"
        args = [sys.executable, "-B", "-m", "evaluation.rank", "rank",
                "--plan", plan, "--review", review, "--out", output]
        result = subprocess.run(args, capture_output=True, text=True, cwd=Path(__file__).resolve().parents[1])
        self.assertNotEqual(result.returncode, 0)
        report = read(output)
        self.assertEqual(report["entrants"]["waiting"]["status"], "blocked")
        self.assertEqual([(x["model"], x["score"]) for x in report["leaderboard"]],
                         [("ok", 20), ("failed", 14)])
        plan.write_text(json.dumps(self.plan, indent=2))
        other = self.base / "changed.json"
        bad = subprocess.run([*args[:-1], other], capture_output=True, cwd=Path(__file__).resolve().parents[1])
        self.assertNotEqual(bad.returncode, 0)
        self.assertFalse(other.exists())
