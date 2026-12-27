"""Vision API adapters for the OpenAI Responses and Anthropic Messages protocols."""

import base64
import json
import math
import os
from time import monotonic
from urllib.request import Request, urlopen

from .agentic_policy_loop import Frame


class ToolAPI:
    """Episode-scoped transcript. Create a separate instance for each episode."""

    def __init__(
        self,
        provider,
        model,
        instructions,
        tools,
        references=(),
        max_output_tokens=2048,
        timeout_s=120,
    ):
        if provider not in ("openai", "anthropic"):
            raise ValueError("Unknown API provider")
        if type(timeout_s) not in (float, int) or not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("timeout_s must be a positive finite duration.")
        self.claude = provider == "anthropic"
        self.model, self.instructions = model, instructions
        self.tools, self.references = tools, references
        self.max_output_tokens, self.timeout_s = max_output_tokens, timeout_s
        self.messages = []

    def blocks(self, parts):
        blocks = []
        for part in parts:
            if isinstance(part, str):
                blocks.append(
                    {"type": "text" if self.claude else "input_text", "text": part}
                )
            else:
                if not isinstance(part, Frame):
                    raise TypeError("Expected text or an encoded Frame")
                data = base64.b64encode(part.data).decode("ascii")
                blocks.extend(self.blocks([part.name]))
                if self.claude:
                    blocks.append(
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": part.mime,
                                "data": data,
                            },
                        }
                    )
                else:
                    blocks.append(
                        {
                            "type": "input_image",
                            "image_url": f"data:{part.mime};base64,{data}",
                        }
                    )
        return blocks

    def __call__(self, obs, feedback, turn):
        deadline = None
        if "remaining_wall_time_s" in obs.state:
            remaining = obs.state["remaining_wall_time_s"]
            if type(remaining) not in (float, int) or not math.isfinite(remaining):
                raise ValueError("remaining_wall_time_s must be a finite duration.")
            if remaining <= 0:
                raise TimeoutError("The model request exhausted its episode budget.")
            deadline = monotonic() + remaining

        # Prior turns retain previous images/decisions. Historical example parts
        # are inserted once, before the first CURRENT observation, in source order.
        parts = list(self.references) if turn == 0 else []
        parts.extend(
            [
                json.dumps({**obs.state, "previous_result": feedback}, allow_nan=False),
                *obs.images,
            ]
        )
        user = {"role": "user", "content": self.blocks(parts)}
        transcript = [*self.messages, user]
        if self.claude:
            url = "https://api.anthropic.com/v1/messages"
            headers = {
                "x-api-key": os.environ["ANTHROPIC_API_KEY"],
                "anthropic-version": "2023-06-01",
            }
            request = dict(
                model=self.model,
                system=self.instructions,
                messages=transcript,
                max_tokens=self.max_output_tokens,
                tools=[
                    {
                        "name": t["name"],
                        "description": t.get("description", t["name"]),
                        "input_schema": t["parameters"],
                    }
                    for t in self.tools
                ],
                tool_choice={"type": "auto", "disable_parallel_tool_use": True},
            )
        else:
            url = "https://api.openai.com/v1/responses"
            headers = {"Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]}
            request = dict(
                model=self.model,
                instructions=self.instructions,
                input=transcript,
                store=False,
                max_output_tokens=self.max_output_tokens,
                parallel_tool_calls=False,
                tool_choice="required",
                tools=[{"type": "function", **t, "strict": False} for t in self.tools],
            )
        if deadline is None:
            body = self.post(url, headers, request)
        else:
            body = self.post(url, headers, request, deadline=deadline)
            # The socket timeout limits individual blocking operations. Discard
            # a late reply before recording it in the next turn's history.
            if monotonic() >= deadline:
                raise TimeoutError("The model request exhausted its episode budget.")
        if self.claude:
            calls = [b for b in body["content"] if b["type"] == "tool_use"]
        else:
            calls = [b for b in body["output"] if b["type"] == "function_call"]
        if len(calls) != 1:
            raise ValueError(
                f"Expected exactly one proposed tool, received {len(calls)}"
            )
        call = calls[0]
        action = {
            "name": call["name"],
            "arguments": (
                call["input"] if self.claude else json.loads(call["arguments"])
            ),
        }
        # Store the proposal as assistant text. The environment receipt is added
        # to the next observation. Provider-specific tool-call IDs never authorize execution.
        self.messages = [
            *transcript,
            {"role": "assistant", "content": json.dumps(action)},
        ]
        return action

    def post(self, url, headers, payload, *, deadline=None):
        raw = json.dumps(payload, allow_nan=False).encode()
        req = Request(
            url, data=raw, headers={**headers, "Content-Type": "application/json"}
        )
        # Preparing the image transcript also consumes the episode budget.
        timeout = self.timeout_s
        if deadline is not None:
            timeout = min(timeout, deadline - monotonic())
            if timeout <= 0:
                raise TimeoutError("The model request exhausted its episode budget.")
        with urlopen(req, timeout=timeout) as response:
            return json.load(response)
