import math
import time

from harbor.agents.terminus_2.terminus_2 import Terminus2


PROGRAM_TIMEOUT_SEC = 5400


class ProgramAgent(Terminus2):
    """Same wall-clock budget as the enclosing Harbor program trial."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        original_call = self._llm.call

        async def call_with_deadline(*, prompt, **options):
            if self._send_full_history:
                options.pop("previous_response_id", None)

            def current_prompt():
                remaining = max(0, math.floor(self._deadline - time.monotonic()))
                return (
                    f"{prompt}\n\n"
                    f"【程序交付倒计时】距服务端作答超时还剩 {remaining} 秒。"
                )

            if hasattr(original_call, "retry_with"):
                # Refresh the same prompt on each Harbor LiteLLM retry.
                def refresh_prompt(state):
                    state.kwargs["prompt"] = current_prompt()

                call = original_call.retry_with(before=refresh_prompt)
                return await call(original_call.__self__, prompt=prompt, **options)
            return await original_call(prompt=current_prompt(), **options)

        self._llm.call = call_with_deadline

    _send_full_history = False

    async def run(self, instruction, environment, context):
        self._deadline = time.monotonic() + PROGRAM_TIMEOUT_SEC
        await super().run(instruction=instruction, environment=environment, context=context)


class FableMax(ProgramAgent):
    _send_full_history = True

    def __init__(self, *args, **kwargs):
        options = dict(kwargs.pop("llm_call_kwargs", None) or {})
        options["extra_body"] = {
            **(options.get("extra_body") or {}),
            "reasoning_effort": "max",
            "max_tokens": 128000,
        }
        kwargs["use_responses_api"] = False
        super().__init__(*args, llm_call_kwargs=options, **kwargs)


class DeepSeekMax(ProgramAgent):
    _send_full_history = True

    def __init__(self, *args, **kwargs):
        options = dict(kwargs.pop("llm_call_kwargs", None) or {})
        options.update(reasoning={"effort": "max"}, max_output_tokens=393216)
        kwargs["use_responses_api"] = True
        super().__init__(*args, llm_call_kwargs=options, **kwargs)
