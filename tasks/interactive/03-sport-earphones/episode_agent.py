"""Host-side Harbor adapter: one Terminus-2 conversation per market.

This module is copied beside run.py in exported packages. It is never installed
in the participant container. The participant cannot call the root controller.
"""
import asyncio
import hashlib
import json
from pathlib import Path
import shlex
import tempfile
import time
import uuid
from datetime import datetime, timezone

from harbor.agents.capabilities import AgentCapabilities
from harbor.agents.terminus_2.terminus_2 import Terminus2
from harbor.models.agent.context import AgentContext
from harbor.models.trajectories.step import Step


SERVICE = "/opt/marketing-task/benchmarks/episode_live.py"
PROTOCOL_PATH = Path(__file__).with_name("protocol.json")


def load_protocol():
    protocol = json.loads(PROTOCOL_PATH.read_text(encoding="utf-8"))
    for field in ("task_id", "task_version", "world_version", "period_word"):
        if not isinstance(protocol.get(field), str) or not protocol[field].strip():
            raise ValueError(f"invalid protocol field {field}")
    for field, minimum in (("rounds", 1), ("clearing_rounds", 0)):
        if type(protocol.get(field)) is not int or protocol[field] < minimum:
            raise ValueError(f"invalid protocol field {field}")
    limits = protocol.get("round_timeout_sec"), protocol.get("max_turns")
    if ("max_turns" not in protocol or type(limits[0]) is not int
            or limits not in ((3600, None), (300, 20))
            or (limits[1] is not None and type(limits[1]) is not int)):
        raise ValueError("invalid interactive round limits")
    return protocol


class ModelDecisionError(ValueError):
    """An effective model failure, not a controller/provider failure."""


class RoundExpired(ModelDecisionError):
    """The original decision window has closed."""


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def opening_report(observation):
    report = _json(observation)
    if len(report.encode("utf-8")) > 64 * 1024:
        return "完整开盘报表已放在 /usr/local/share/marketing-task/live/observation.json，可在终端按需读取。\n"
    return "```json\n" + report + "\n```\n"


async def control(environment, request):
    payload = _json(request)
    # A rejected submission may need to replay the entire committed prefix.
    timeout = 360 if request.get("allow_retry") else 90
    if len(payload.encode()) < 48 * 1024:
        command = f"/usr/local/bin/python3 -I {SERVICE} request {shlex.quote(payload)}"
        result = await environment.exec(command=command, user="root", timeout_sec=timeout)
    else:
        # Linux limits each exec argument to 128 KiB. The action contract allows
        # 256 KiB, so use a root-only input file for larger requests.
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "request.json"
            source.write_text(payload + "\n")
            source.chmod(0o600)
            target = "/var/lib/marketing-task/controller-request.json"
            await environment.upload_file(source_path=source, target_path=target)
            result = await environment.exec(
                command=f"/usr/local/bin/python3 -I {SERVICE} request - < {target}",
                user="root", timeout_sec=timeout)
    if result.return_code != 0:
        raise RuntimeError("market controller request failed: " + (result.stderr or "")[:2000])
    response = json.loads(result.stdout)
    if response.get("status") in ("rejected", "infrastructure_error"):
        raise RuntimeError("market controller: " + response.get("reason", "request failed"))
    return response


async def start_service(environment):
    # No credentials, seeds, reference policy, or private interpreter path enter
    # the buyer's process. There is no sudo/step command available to the buyer.
    result = await environment.exec(
        command=(f"/usr/local/bin/python3 -I {SERVICE} serve "
                 ">/var/lib/marketing-task/service.log 2>&1 </dev/null &"),
        user="root", timeout_sec=10)
    if result.return_code != 0:
        raise RuntimeError("could not start market controller")
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        ready = await environment.exec(
            command="test -S /var/lib/marketing-task/interactive/control.sock", user="root", timeout_sec=5)
        if ready.return_code == 0:
            return
        await asyncio.sleep(0.2)
    raise RuntimeError("market controller did not become ready")


async def reset_action(environment):
    # A directory or participant-imposed permission prevents a fresh submission.
    # Other errors, including a missing interpreter or filesystem failure, are infrastructure.
    script = '''from pathlib import Path
try:
    Path('/workspace/action.json').unlink(missing_ok=True)
except (IsADirectoryError, PermissionError):
    raise SystemExit(65)
'''
    result = await environment.exec(
        command="python3 -I -c " + shlex.quote(script),
        user="buyer", timeout_sec=10)
    if result.return_code == 65:
        raise ModelDecisionError("cannot clear previous action.json; submit a regular file")
    if result.return_code != 0:
        raise RuntimeError("could not prepare the new action file")


async def read_action(environment):
    # Read as buyer, never as root. Symlinks/devices/FIFOs and oversized output
    # cannot turn submission parsing into a privileged file read or a hang.
    script = '''import errno, json, os, stat
try:
    fd = os.open('/workspace/action.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError('action.json must be a regular file')
        raw = source.read(262145)
    if len(raw) > 262144:
        raise ValueError('action exceeds 256 KiB')
    def bad_constant(value):
        raise ValueError('non-finite JSON number')
    action = json.loads(raw.decode('utf-8'), parse_constant=bad_constant)
    if not isinstance(action, dict):
        raise ValueError('action must be a JSON object')
    print(json.dumps({'action': action}, ensure_ascii=False, allow_nan=False))
except OSError as error:
    if error.errno not in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.EACCES, errno.EPERM,
                           errno.EISDIR, errno.ENXIO, errno.ENODEV):
        raise
    print(json.dumps({'error': str(error)}, ensure_ascii=False))
except (UnicodeError, ValueError, RecursionError) as error:
    print(json.dumps({'error': str(error)}, ensure_ascii=False))
'''
    result = await environment.exec(command="python3 -I -c " + shlex.quote(script),
                                    user="buyer", timeout_sec=10)
    if result.return_code != 0:
        raise RuntimeError("submission reader failed")
    response = json.loads(result.stdout)
    if "error" in response:
        raise ModelDecisionError(response["error"])
    return response["action"]


def _add_context(total, current, round_number, *, rejection=None):
    for key in ("n_input_tokens", "n_output_tokens", "n_cache_tokens"):
        value = getattr(current, key)
        if value is not None:
            setattr(total, key, (getattr(total, key) or 0) + value)
    if current.cost_usd is not None:
        total.cost_usd = (total.cost_usd or 0) + current.cost_usd
    row = dict(round=round_number, **current.model_dump(exclude={"rollout_details"}))
    if rejection is None:
        total.metadata["rounds"].append(row)
    else:
        total.metadata["rejections"].append({**row, **rejection})


async def submit_round(agent, instruction, opening, environment, context):
    number = opening["round"]
    allow_retry = agent.decision_kind == "model" and agent.protocol["max_turns"] is None
    await reset_action(environment)
    agent.round_deadline = asyncio.get_running_loop().time() + agent.protocol["round_timeout_sec"]
    message = instruction if number == 1 else "上一轮已执行，继续本局经营。"
    attempt = 0
    while True:
        attempt += 1
        agent.round_context = None
        try:
            action, decision, current = await agent.decide_round(message, opening, environment)
        except ModelDecisionError as error:
            if not allow_retry or isinstance(error, RoundExpired):
                raise
            current = agent.round_context
            receipt = dict(status="retry", reason=str(error))
        else:
            receipt = await control(environment, dict(
                op="submit", round=number, observation_sha256=opening["observation_sha256"],
                action=action, decision=decision, allow_retry=allow_retry))
        retry = receipt["status"] == "retry"
        rejection = dict(attempt=attempt, reason=receipt["reason"]) if retry else None
        _add_context(context, current, number, rejection=rejection)
        agent.round_context = None
        if not retry:
            (agent.logs_dir / "receipt.json").write_text(_json(receipt) + "\n")
            if receipt["status"] in ("running", "ok"):
                context.metadata["completed_rounds"] += 1
                context.metadata["first_pass_rounds"] += int(attempt == 1)
            return receipt

        # Keep the accepted trajectory at the path checked by the aggregator.
        rejected = agent.logs_dir.with_name(f"rejected-{number:03d}-{attempt:03d}")
        agent.logs_dir.rename(rejected)
        (rejected / "rejection.json").write_text(_json(receipt) + "\n")
        agent.logs_dir.mkdir()
        remaining = agent.round_deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise RoundExpired(f"round {number} expired after rejection: {receipt['reason']}")
        message = (f"本轮第 {attempt} 次提交未生效。校验提示：{receipt['reason']}\n"
                   f"市场尚未推进，剩余约 {remaining:.0f} 秒。请检查 /workspace/action.json，"
                   "按公开接口修正，重新写入完整动作并确认。\n")


async def run_market(agent, instruction, environment, context):
    root_logs = agent.logs_dir
    # Harbor bind-mounts logs_dir into the buyer container. Keep authoritative
    # model responses outside that mount, where later rounds cannot alter them
    # or plant symlinks for the host-side writer.
    trusted_logs = root_logs.with_name(root_logs.name + "-trusted")
    trusted_logs.mkdir(parents=True, exist_ok=False)
    context.metadata = dict(mode="interactive", base_agent="terminus-2", rounds=[], rejections=[],
                            completed_rounds=0, first_pass_rounds=0,
                            decision_kind=agent.decision_kind,
                            evidence_directory=trusted_logs.name,
                            round_timeout_sec=agent.protocol["round_timeout_sec"],
                            round_max_turns=agent.protocol["max_turns"])
    round_number = None
    try:
        while True:
            opening = await control(environment, {"op": "observe"})
            if opening["status"] != "running":
                break
            round_number = opening["round"]
            observation = opening["observation"]
            if (type(round_number) is not int or not 1 <= round_number <= agent.protocol["rounds"]
                    or observation.get("round") != round_number or observation.get("rounds") != agent.protocol["rounds"]):
                raise RuntimeError("live observation does not match the host round protocol")
            agent.logs_dir = trusted_logs / f"round-{round_number:03d}"
            agent.logs_dir.mkdir(parents=True, exist_ok=False)
            agent.round_context = None
            try:
                receipt = await submit_round(agent, instruction, opening, environment, context)
                if receipt["status"] != "running":
                    break
            except ModelDecisionError as error:
                # Partial model usage was saved by decide_round even when no
                # valid action was produced; do not silently drop its cost.
                partial = getattr(agent, "round_context", None)
                if partial is not None:
                    _add_context(context, partial, round_number)
                (trusted_logs / "failure.json").write_text(_json(dict(
                    round=round_number, kind="invalid", reason=str(error))) + "\n")
                await control(environment, dict(op="fail", round=round_number, kind="invalid", reason=str(error)))
                break
        await control(environment, {"op": "close"})
    except BaseException as error:
        partial = getattr(agent, "round_context", None)
        if partial is not None:
            _add_context(context, partial, round_number)
        reason = f"{type(error).__name__}: {error}"[:2000]
        (trusted_logs / "controller-error.json").write_text(_json(dict(round=round_number, reason=reason)) + "\n")
        try:
            await control(environment, dict(op="fail", round=round_number, kind="infrastructure_error",
                                            reason=reason))
        except Exception:
            pass  # Original controller/provider error remains the trial failure.
        raise
    finally:
        agent.logs_dir = root_logs
        started = round_number or 0
        context.metadata["first_pass_rate"] = context.metadata["first_pass_rounds"] / started if started else None
        context.metadata["completed_market"] = context.metadata["completed_rounds"] == agent.protocol["rounds"]
        (trusted_logs / "interactive-context.json").write_text(context.model_dump_json(indent=2) + "\n")


class InteractiveAgent(Terminus2):
    """The standard Terminus-2 harness, gated to one decision round at a time."""
    # This adapter keeps per-round ATIF files; it does not claim a single merged
    # ATIF/resumable trajectory or support generic Harbor trajectory loading.
    capabilities = AgentCapabilities()
    decision_kind = "model"

    def __init__(self, *args, **kwargs):
        self.protocol = load_protocol()
        trajectory_config = kwargs.get("trajectory_config")
        if isinstance(trajectory_config, dict):
            for option in ("linear_history", "raw_content"):
                if trajectory_config.get(option):
                    raise ValueError(f"round verification requires one trajectory with tool calls; {option} is unsupported")
        for key, value in (("max_turns", self.protocol["max_turns"]), ("record_terminal_session", False)):
            if key in kwargs and kwargs[key] != value:
                raise ValueError(f"this task freezes {key}={value}")
            kwargs[key] = value
        if self.protocol["max_turns"] is None and any(
            kwargs.get(key) is not None for key in ("episodes", "max_episodes")
        ):
            raise ValueError("this task does not set a turn limit")
        super().__init__(*args, **kwargs)

    @staticmethod
    def name():
        return "episode-interactive-terminus-2"

    def version(self):
        return self.protocol["task_version"]

    async def setup(self, environment):
        await start_service(environment)
        await super().setup(environment)

    async def run(self, instruction, environment, context):
        # Harbor uses session_id for trajectory and provider session headers.
        previous_id = self.session_id
        self.session_id = previous_id or str(uuid.uuid4())
        self._chat = None
        try:
            await run_market(self, instruction, environment, context)
        finally:
            self._chat = None
            self.session_id = previous_id

    async def _summarize(self, chat, original_instruction, session):
        # Terminus replaces the pending prompt with the handoff on compaction.
        # Keep the current opening or correction even at a round boundary.
        handoff, refs = await super()._summarize(
            chat, "持续经营同一市场。保留已执行安排、当前约束、长期计划和待办事项。", session)
        return handoff + "\n\n" + original_instruction, refs

    async def _continue_round(self, prompt):
        # Run the native loop on the existing Chat. Only confirmation, logs and
        # usage accounting start over for each attempt.
        self._reset_per_run_state()
        self._context = self.round_context
        chat = self._chat
        terminal = self._limit_output_length(await self._session.get_incremental_output())
        if terminal:
            prompt += "\n终端最新输出：\n" + terminal
        self._trajectory_steps.append(Step(step_id=1, source="user", message=prompt,
                                           timestamp=datetime.now(timezone.utc).isoformat()))
        inputs, outputs = chat.total_input_tokens, chat.total_output_tokens
        cached, cost = chat.total_cache_tokens, chat.total_cost
        try:
            await self._run_agent_loop(initial_prompt=prompt, chat=chat, original_instruction=prompt)
        finally:
            # Chat counters span the market. Summary calls are already per attempt.
            usage = self._subagent_metrics
            self._context.n_input_tokens = chat.total_input_tokens - inputs + usage.total_prompt_tokens
            self._context.n_output_tokens = chat.total_output_tokens - outputs + usage.total_completion_tokens
            self._context.n_cache_tokens = chat.total_cache_tokens - cached + usage.total_cached_tokens
            self._context.cost_usd = (chat.total_cost - cost + usage.total_cost_usd) or None
            self._context.metadata = dict(n_episodes=self._n_episodes,
                                          api_request_times_msec=self._api_request_times,
                                          summarization_count=self._summarization_count)
            self._dump_trajectory()

    async def decide_round(self, instruction, opening, environment):
        round_number = opening["round"]
        period_word = self.protocol["period_word"]
        count = self.protocol["rounds"]
        if self._chat is None:
            instruction += "\n本局持续对话，每次完成确认只结束当前轮。"
        prompt = (instruction + f"\n\n## 当前经营{period_word}（{round_number}/{count}）\n"
                  "以下是当期开盘报表。请核对后将本期经营安排写入 /workspace/action.json，"
                  "按交付说明完成确认。每期只执行一份通过校验的安排。"
                  "可以使用终端计算，并保留工作笔记供下次开盘查阅。\n"
                   + opening_report(opening["observation"]))
        if self.protocol["max_turns"] is None:
            prompt += "\n校验失败会返回原因，可在本轮原时限内修正重交。通过后立即生效，不能撤回。"
        self.round_context = AgentContext()
        timeout = self.protocol["round_timeout_sec"]
        deadline = asyncio.timeout_at(self.round_deadline)
        self._trajectory_steps = []
        try:
            async with deadline:
                if self._chat is None:
                    await super().run(prompt, environment, self.round_context)
                else:
                    await self._continue_round(prompt)
        except TimeoutError:
            if deadline.expired():
                if self.protocol["max_turns"] is None:
                    raise RoundExpired(f"round {round_number} exceeded {timeout} seconds") from None
                # Terminus' wall clock covers provider waits and terminal I/O.
                # Prior responses do not tell us which operation used up this budget.
                raise TimeoutError(f"round {round_number} exceeded {timeout} seconds; "
                                   "model time cannot be attributed") from None
            raise
        finally:
            (self.logs_dir / "context.json").write_text(self.round_context.model_dump_json(indent=2) + "\n")
            if self._trajectory_steps and not (self.logs_dir / "trajectory.json").exists():
                # A provider can fail before Terminus serializes the final ATIF.
                # Keep actual in-memory events separately from successful evidence.
                events = [step.model_dump(mode="json", exclude_none=True) for step in self._trajectory_steps]
                (self.logs_dir / "partial-events.json").write_text(_json(events) + "\n")
        calls = len((self.round_context.metadata or {}).get("api_request_times_msec", []))
        trajectory = self.logs_dir / "trajectory.json"
        if not calls or not trajectory.is_file():
            raise RuntimeError("no verifiable model response for this round")
        raw = trajectory.read_bytes()
        trusted_steps = [s.model_dump(mode="json", exclude_none=True) for s in self._trajectory_steps]
        saved_steps = json.loads(raw).get("steps", [])
        # Check the controller's in-memory events, not participant-writable
        # trajectory content. Normalize optional null fields before comparing.
        def without_none(value):
            if isinstance(value, dict):
                return {k: without_none(v) for k, v in value.items() if v is not None}
            if isinstance(value, list):
                return [without_none(v) for v in value]
            return value
        if without_none(saved_steps) != without_none(trusted_steps):
            raise RuntimeError("saved model trajectory differs from trusted controller events")
        steps = [s for s in trusted_steps
                 if s.get("source") == "agent" and not s.get("is_copied_context")]
        def completed(step):
            return any(t.get("function_name") == "mark_task_complete" for t in step.get("tool_calls", []) or [])
        if len(steps) < 2 or not all(completed(s) for s in steps[-2:]):
            max_turns = self.protocol["max_turns"]
            if max_turns is None or min(calls, len(steps)) < max_turns:
                # The native loop can also return early when its terminal disappears.
                raise RuntimeError(f"round {round_number} ended before confirmation or exhaustion of model turns")
            raise ModelDecisionError(f"round {round_number} did not confirm completion within {max_turns} turns")
        action = await read_action(environment)
        if self.protocol["max_turns"] is None and asyncio.get_running_loop().time() >= self.round_deadline:
            raise RoundExpired(f"round {round_number} exceeded {timeout} seconds")
        decision = dict(kind="model", agent="terminus-2", model=self.model_name,
                        model_calls=calls, trajectory_sha256=hashlib.sha256(raw).hexdigest())
        return action, decision, self.round_context
