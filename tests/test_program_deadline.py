import asyncio
import importlib.util
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from evaluation.export import REGISTRY
from evaluation.program_bundle import build

HAS_HARBOR = importlib.util.find_spec("harbor") is not None


class ProgramBundleTests(unittest.TestCase):
    def test_all_20_questions_start_with_the_deadline(self):
        for agent, protocol in (("FableMax", "chat_completions"), ("DeepSeekMax", "responses")):
            with self.subTest(agent=agent), tempfile.TemporaryDirectory() as directory:
                bundle = Path(directory) / "program.zip"
                build(bundle, agent)
                with ZipFile(bundle) as archive:
                    self.assertIn(f"protocol: {protocol}", archive.read("benchmark.yaml").decode())
                    self.assertEqual(sum(name.endswith("/agent.py") for name in archive.namelist()), 20)
                    self.assertEqual(sum(name.endswith("/task.toml") for name in archive.namelist()), 20)
                    for entry in REGISTRY.values():
                        question = Path(entry["program"]["path"]).name
                        root = f"{question}/tasks/market-001"
                        for name in ("instruction.md", "environment/instruction.md"):
                            opening = archive.read(f"{root}/{name}").decode().splitlines()[0]
                            self.assertIn("必须在 90 分钟内", opening)
                        config = tomllib.loads(archive.read(f"{root}/task.toml").decode())
                        self.assertEqual(config["agent"]["timeout_sec"], 5400)


@unittest.skipUnless(HAS_HARBOR, "requires Harbor")
class ProgramAgentTests(unittest.TestCase):
    def test_countdown_on_model_calls_and_harbor_retries(self):
        from tenacity import retry, stop_after_attempt
        from evaluation import program_agent

        for agent_type in (program_agent.FableMax, program_agent.DeepSeekMax):
            with self.subTest(agent=agent_type.__name__):
                requests = []
                history = [{"role": "user", "content": "original history"}]

                class Model:
                    @retry(stop=stop_after_attempt(2), reraise=True)
                    async def call(self, *, prompt, **options):
                        requests.append((prompt, options))
                        if len(requests) == 1:
                            raise RuntimeError("transient error")

                def init(instance, **kwargs):
                    instance._llm = Model()
                    instance._test_options = kwargs["llm_call_kwargs"]

                async def run(instance, **kwargs):
                    await instance._llm.call(prompt="opening", message_history=history)
                    await instance._llm.call(
                        prompt="follow-up",
                        message_history=history,
                        previous_response_id="unused",
                        **instance._test_options,
                    )

                with (
                    patch.object(program_agent.Terminus2, "__init__", init),
                    patch.object(program_agent.Terminus2, "run", run),
                    patch.object(program_agent, "time") as clock,
                ):
                    clock.monotonic.side_effect = [100, 101, 110, 5600]
                    agent = agent_type()
                    asyncio.run(agent.run("task", None, None))

                for (prompt, options), remaining in zip(requests, (5399, 5390, 0), strict=True):
                    self.assertEqual(prompt.count("程序交付倒计时"), 1)
                    self.assertIn(f"还剩 {remaining} 秒", prompt)
                    self.assertIs(options["message_history"], history)
                    self.assertNotIn("previous_response_id", options)
                if agent_type is program_agent.FableMax:
                    self.assertEqual(requests[-1][1]["extra_body"]["max_tokens"], 128000)
                else:
                    self.assertEqual(requests[-1][1]["max_output_tokens"], 393216)
