"""Exercise native Terminus chat, compaction and evidence with an offline model."""
import asyncio
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from evaluation.export import REGISTRY, ROOT


@unittest.skipUnless(importlib.util.find_spec("harbor"), "requires Harbor")
class ConversationTests(unittest.TestCase):
    def test_retry_next_round_compaction_and_new_market(self):
        from harbor.llms.base import LLMResponse
        from harbor.models.metric import UsageInfo

        path = ROOT / REGISTRY["01"]["interactive"]["path"] / "episode_agent.py"
        spec = importlib.util.spec_from_file_location("episode_agent", path)
        host = importlib.util.module_from_spec(spec)
        # A bytecode cache inside a frozen bundle would invalidate its manifest.
        with patch.object(sys, "dont_write_bytecode", True):
            spec.loader.exec_module(host)
        calls = []
        submissions = []
        deadlines = []
        usage = UsageInfo(prompt_tokens=10, completion_tokens=4, cache_tokens=2, cost_usd=0.01)

        async def respond(prompt, message_history, **kwargs):
            calls.append((agent._chat, prompt, list(message_history)))
            answer = json.dumps(dict(analysis="ok", plan="done", commands=[], task_complete=True))
            return LLMResponse(content=answer, usage=usage)

        async def control(environment, req):
            if req["op"] == "observe":
                n = 1 if len(submissions) < 2 else 2
                return dict(status="running", round=n, observation_sha256=str(n),
                            observation=dict(round=n, rounds=2, marker=f"opening-{n}"))
            if req["op"] == "submit":
                submissions.append(req)
                deadlines.append(agent.round_deadline)
                if len(submissions) == 1:
                    return dict(status="retry", reason="correct the offer")
                return dict(status="running" if req["round"] == 1 else "ok")
            return dict(status="closed")

        with tempfile.TemporaryDirectory() as tmp, patch.object(host.Terminus2, "_init_llm") as llm, \
                patch.object(host, "control", control), patch.object(host, "reset_action", AsyncMock()), \
                patch.object(host, "read_action", AsyncMock(return_value={})):
            llm.return_value.call = respond
            llm.return_value.get_model_context_limit.return_value = 100000
            agent = host.InteractiveAgent(logs_dir=Path(tmp) / "first", model_name="openai/test")
            agent.protocol["rounds"] = 2
            agent._session = AsyncMock()
            agent._session.get_incremental_output.return_value = ""
            agent._session.capture_pane.return_value = ""
            agent._session.is_session_alive.return_value = True
            agent._count_total_tokens = lambda chat: 0
            ids = []
            for name in ("first", "second"):
                submissions.clear()
                agent.logs_dir = Path(tmp) / name
                context = host.AgentContext()
                asyncio.run(agent.run(name + " brief", None, context))
                self.assertEqual(context.n_input_tokens, 60)
                self.assertEqual(context.n_output_tokens, 24)
                self.assertEqual(context.n_cache_tokens, 12)
                self.assertAlmostEqual(context.cost_usd, 0.06)
                self.assertEqual(deadlines[-3], deadlines[-2])
                self.assertGreater(deadlines[-1], deadlines[-2])
                self.assertEqual([r["decision"]["model_calls"] for r in submissions], [2, 2, 2])
                self.assertEqual([len(h) for _, _, h in calls[-6:]], [0, 2, 4, 6, 8, 10])
                self.assertTrue(all(c is calls[-1][0] for c, _, _ in calls[-6:]))
                self.assertIn("correct the offer", calls[-4][1])
                self.assertIn("opening-2", calls[-2][1])
                self.assertNotIn(name + " brief", calls[-2][1])
                self.assertIn(name + " brief", calls[-2][2][0]["content"])
                logs = Path(tmp) / (name + "-trusted")
                trajectories = [json.loads(p.read_text()) for p in logs.glob("*/trajectory.json")]
                self.assertEqual(len(trajectories), 3)
                self.assertEqual(len({t["session_id"] for t in trajectories}), 1)
                ids.append(trajectories[0]["session_id"])
            self.assertNotEqual(*ids)
            self.assertIsNot(calls[0][0], calls[6][0])

            # Force the real three-call Harbor summary at the second opening.
            submissions.clear()
            calls.clear()
            agent.logs_dir = Path(tmp) / "compressed"
            agent._count_total_tokens = lambda chat: 99000 if len(calls) == 4 else 0
            context = host.AgentContext()
            asyncio.run(agent.run("compressed brief", None, context))
            self.assertEqual(context.n_input_tokens, 90)
            self.assertEqual(context.metadata["rounds"][-1]["metadata"]["summarization_count"], 1)
            self.assertIn("opening-2", calls[-2][1])
            self.assertLess(len(calls[-2][2]), 8)
            self.assertTrue(context.metadata["completed_market"])
