"""Exercise the shipped controller without Docker or model calls."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import tomllib
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from evaluation.export import REGISTRY, ROOT


class Session:
    definition_hash = "synthetic"

    def __init__(self, seed, *, version):
        self.total = 0
        self.round = 1

    def observe(self):
        return dict(round=self.round, rounds=2, total=self.total)

    def step(self, action):
        self.total += action["amount"]  # Deliberately mutate before validation.
        if action["amount"] < 0:
            raise ValueError("negative amount")
        self.round += 1

    def finish(self):
        return dict(operating_rounds=2, clearing_rounds=0, operating_gain_fen=self.total)


class InteractiveTests(unittest.TestCase):
    def test_time_and_turn_budgets(self):
        self.assertEqual(len(REGISTRY), 20)
        for number, entry in REGISTRY.items():
            with self.subTest(task=number):
                program = ROOT / entry["program"]["path"]
                self.assertEqual(tomllib.loads((program / "task.toml").read_text())["agent"]["timeout_sec"], 5400)
                bundle = ROOT / entry["interactive"]["path"]
                protocol = json.loads((bundle / "protocol.json").read_bytes())
                self.assertEqual(protocol["task_version"], entry["interactive"]["version"])
                self.assertEqual(protocol["world_version"], entry["world"])
                self.assertEqual(protocol["round_timeout_sec"], 3600)
                self.assertIsNone(protocol["max_turns"])
                markets = list((bundle / "tasks").glob("market-*/task.toml"))
                self.assertEqual(len(markets), len(entry["seeds"]))
                for config in markets:
                    task = tomllib.loads(config.read_text())
                    self.assertEqual(task["task"]["version"], protocol["task_version"])
                    self.assertNotIn("timeout_sec", task["agent"])

    def test_retry_restores_opening_and_commits_exactly_once(self):
        bundle = ROOT / REGISTRY["02"]["interactive"]["path"]
        private = bundle / "tasks/market-001/environment/private"
        # Import the released controller in isolation without writing to the frozen bundle.
        with (patch.dict(sys.modules), patch.object(sys, "path", [str(private), *sys.path]),
              patch.object(sys, "dont_write_bytecode", True)):
            sys.modules.pop("benchmarks", None)  # The export CLI uses the same package name.
            from benchmarks import episode_live

        task = SimpleNamespace(Session=Session, InvalidAction=ValueError, VERSION="test", ROUNDS=2, CLEARING_ROUNDS=0)
        decision = dict(kind="model", agent="mock", model="mock", model_calls=1, trajectory_sha256="a"*64)
        with TemporaryDirectory() as temp:
            state = Path(temp) / "state"
            market = episode_live.LiveMarket(state, 1, task.VERSION, task=task)
            for number, amount in enumerate((3, 5), start=1):
                before = market.handle({"op": "observe"})
                request = dict(op="submit", round=number, observation_sha256=before["observation_sha256"],
                               decision=decision, action={"amount": amount}, allow_retry=True)
                bad = dict(request, action={"amount": -9})
                self.assertEqual(market.handle(bad)["status"], "retry")
                self.assertEqual(market.handle({"op": "observe"}), before)
                self.assertEqual(market.session.observe(), before["observation"])
                accepted = market.handle(request)
                self.assertEqual(accepted["status"], "running" if number == 1 else "ok")
                self.assertEqual(market.handle(request), accepted)
                self.assertEqual(market.handle(bad)["status"], "rejected")
            self.assertEqual(len((state / "actions.jsonl").read_text().splitlines()), 2)
            replay = episode_live.verify(Path(temp) / "verified", state, task=task)
            self.assertEqual(replay["operating_gain_fen"], 8)
