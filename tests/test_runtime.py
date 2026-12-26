import json
import re
import tomllib
import unittest

from evaluation.export import REGISTRY, ROOT
from evaluation.rank import freeze


class RuntimeTests(unittest.TestCase):
    def test_interactive_correction_is_consistent_across_markets(self):
        agents, controllers = set(), set()
        for entry in REGISTRY.values():
            root = ROOT / entry["interactive"]["path"]
            agents.add((root / "episode_agent.py").read_bytes())
            for task in (root / "tasks").glob("market-*"):
                env = task / "environment"
                controllers.add((env / "private/benchmarks/episode_live.py").read_bytes())
                delivery = (env / "delivery.md").read_text()
                self.assertIn("计时不重置", delivery)
                self.assertIn("各轮决策和当轮纠错沿用同一段对话", delivery)
                self.assertIn(delivery.strip(), (task / "instruction.md").read_text())
        self.assertEqual(len(agents), 1)
        self.assertEqual(len(controllers), 1)

    def test_interactive_instructions_and_versions(self):
        for entry in REGISTRY.values():
            package = entry["interactive"]
            root = ROOT / package["path"]
            protocol = json.loads((root / "protocol.json").read_bytes())
            self.assertEqual(package["version"], protocol["task_version"])
            self.assertEqual(protocol["round_timeout_sec"], 3600)
            instructions = set()
            for task in (root / "tasks").glob("market-*"):
                env = task / "environment"
                version = tomllib.loads((task / "task.toml").read_text())["task"]["version"]
                self.assertEqual(version, package["version"])
                text = (task / "instruction.md").read_text()
                instructions.add(text)
                self.assertEqual(text, (env / "instruction.md").read_text())
                self.assertIn("每轮限时 60 分钟", text)
                self.assertIn("连续两次确认 `task_complete`", text)
                self.assertIn("历史目录不单独保存", text)
                self.assertNotRegex(text, r"\]\((?!https?://)")
                for path in re.findall(r"`/usr/local/share/marketing-task/public/([^`]+)`", text):
                    self.assertTrue((env / "public" / path).is_file(), path)
            self.assertEqual(len(instructions), 1)

    def test_bundles_use_local_runtime(self):
        requirements = (ROOT / "runtime/requirements.txt").read_bytes()
        for mode in ("program", "interactive"):
            plan = freeze(ROOT / "tasks", mode, ["reference"], 1, 0, True)
            self.assertEqual(len(plan["tasks"]), 20)
            for entry in REGISTRY.values():
                root = ROOT / entry[mode]["path"]
                self.assertFalse((root / "solution").exists())
                self.assertFalse((root / "reference_strategy.py").exists())
                folders = [root] if mode == "program" else list((root / "tasks").glob("market-*"))
                self.assertEqual(len(folders), 1 if mode == "program" else len(entry["seeds"]))
                for folder in folders:
                    env = folder / "environment"
                    self.assertEqual((env / "requirements.txt").read_bytes(), requirements)
                    self.assertIn("FROM ${MARKETGAME_RUNTIME} AS market", (env / "Dockerfile").read_text())
                    compose = (env / "docker-compose.yaml").read_text()
                    self.assertIn("network_mode: none", compose)
                    self.assertNotIn("platform:", compose)
