"""Model back-ends for the simulated host and player.

Two providers, picked with a spec string:

* ``anthropic:MODEL`` (e.g. ``anthropic:claude-opus-5-5``, ``anthropic:claude-haiku-5-5``) uses the
  official ``anthropic`` Python SDK. Install it with ``pip install -e '.[harness]'`` and sign in
  with ``ant auth login`` or set ``ANTHROPIC_API_KEY``.
* ``openai:MODEL@BASE_URL`` (e.g. ``openai:llama3.1:8b@http://localhost:11434/v1``) talks to any
  OpenAI-compatible chat-completions server: Ollama, llama.cpp's server, vLLM, LM Studio. It needs
  no extra packages. ``OPENAI_API_KEY`` is sent if set.

Both expose the same two things: ``agent(system, tools)`` for a host that may call tools, and
``chat(system)`` for a plain conversation (the player, or the no-tools baseline host). Token use
is counted on the model object so the report can show what a batch cost.
"""

from __future__ import annotations

import asyncio
import json
import os
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

ToolRunner = Callable[[str, dict[str, Any]], Awaitable[str]]

# Models that refuse some requests through safety classifiers; for these the request opts in to
# server-side fallbacks so a refusal is retried on another model instead of ending the session.
FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-1", "claude-fable-5-2"}

# Dollars per million tokens (input, output), for the cost line in the report only.
PRICES = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.0, 40.0),
}


@dataclass
class Usage:
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    calls: int = 0
    refusals: int = 0

    def cost(self, model: str) -> float | None:
        if model not in PRICES:
            return None
        pin, pout = PRICES[model]
        # Cache reads bill at a tenth of input, cache writes at 1.25x (5-minute cache).
        return (self.input * pin + self.cache_read * pin * 0.1 + self.cache_write * pin * 1.25
                + self.output * pout) / 1e6


@dataclass
class Model:
    spec: str
    usage: Usage = field(default_factory=Usage)

    @property
    def name(self) -> str:
        return self.spec.split(":", 1)[1].split("@", 1)[0]

    def agent(self, system: str, tools: list[dict[str, Any]], run_tool: ToolRunner) -> "Agent":
        raise NotImplementedError

    def chat(self, system: str) -> "Chat":
        return Chat(self.agent(system, [], _no_tools))


async def _no_tools(name: str, args: dict[str, Any]) -> str:  # pragma: no cover - never called
    return json.dumps({"ok": False, "say": "No tools are available."})


class Agent:
    """One conversation with a model. ``send`` takes a user message and returns the model's final
    text for that turn, running any tool calls in between."""

    async def send(self, text: str) -> str:
        raise NotImplementedError


class Chat:
    def __init__(self, agent: Agent) -> None:
        self.agent = agent

    async def say(self, text: str) -> str:
        return await self.agent.send(text)


# ------------------------------------------------------------------------------- Anthropic

class AnthropicModel(Model):
    def __init__(self, spec: str, effort: str | None = None, max_tokens: int = 8000) -> None:
        super().__init__(spec)
        try:
            import anthropic  # noqa: PLC0415 - optional dependency
        except ImportError as exc:  # pragma: no cover - depends on the environment
            raise SystemExit("The anthropic package is not installed. Run: pip install -e '.[harness]'") from exc
        self.client = anthropic.AsyncAnthropic()
        self.effort = effort
        self.max_tokens = max_tokens

    async def create(self, **kw: Any) -> Any:
        kw.update(model=self.name, max_tokens=self.max_tokens, cache_control={"type": "ephemeral"})
        if self.effort:
            kw["output_config"] = {"effort": self.effort}
        if self.name in FALLBACK_MODELS:
            resp = await self.client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kw)
        else:
            resp = await self.client.messages.create(**kw)
        u = resp.usage
        self.usage.calls += 1
        self.usage.input += u.input_tokens or 0
        self.usage.output += u.output_tokens or 0
        self.usage.cache_read += getattr(u, "cache_read_input_tokens", 0) or 0
        self.usage.cache_write += getattr(u, "cache_creation_input_tokens", 0) or 0
        return resp

    def agent(self, system: str, tools: list[dict[str, Any]], run_tool: ToolRunner) -> Agent:
        return AnthropicAgent(self, system, tools, run_tool)


class AnthropicAgent(Agent):
    def __init__(self, model: AnthropicModel, system: str, tools: list[dict[str, Any]], run_tool: ToolRunner) -> None:
        self.model = model
        self.system = system
        self.tools = [{"name": t["name"], "description": t["description"], "input_schema": t["schema"]} for t in tools]
        self.run_tool = run_tool
        self.messages: list[dict[str, Any]] = []

    async def send(self, text: str) -> str:
        self.messages.append({"role": "user", "content": text})
        for _ in range(25):  # tool rounds per turn
            kw: dict[str, Any] = {"system": self.system, "messages": self.messages}
            if self.tools:
                kw["tools"] = self.tools
            resp = await self.model.create(**kw)
            # Keep the content exactly as returned (thinking blocks must be passed back unchanged).
            self.messages.append({"role": "assistant", "content": resp.content})
            if resp.stop_reason == "refusal":
                self.model.usage.refusals += 1
                return "[the model declined to answer]"
            if resp.stop_reason == "pause_turn":
                continue
            calls = [b for b in resp.content if getattr(b, "type", None) == "tool_use"]
            if resp.stop_reason == "tool_use" and calls:
                results = []
                for b in calls:
                    out = await self.run_tool(b.name, dict(b.input or {}))
                    results.append({"type": "tool_result", "tool_use_id": b.id, "content": out})
                self.messages.append({"role": "user", "content": results})
                continue
            return " ".join(b.text for b in resp.content if getattr(b, "type", None) == "text").strip()
        return "[too many tool calls in one turn]"


# ------------------------------------------------------------------------- OpenAI-compatible

class OpenAICompatModel(Model):
    def __init__(self, spec: str, max_tokens: int = 2000, timeout: float = 300) -> None:
        super().__init__(spec)
        if "@" not in spec:
            raise SystemExit(f"Give the server address: openai:MODEL@http://host:port/v1 (got {spec!r})")
        self.base = spec.split("@", 1)[1].rstrip("/")
        self.max_tokens = max_tokens
        self.timeout = timeout

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        headers = {"Content-Type": "application/json"}
        if key := os.environ.get("OPENAI_API_KEY"):
            headers["Authorization"] = f"Bearer {key}"
        req = urllib.request.Request(f"{self.base}/chat/completions", data=json.dumps(body).encode(), headers=headers)
        with urllib.request.urlopen(req, timeout=self.timeout) as r:  # noqa: S310 - user-supplied server
            return json.loads(r.read())

    async def create(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
        body: dict[str, Any] = {"model": self.name, "messages": messages, "max_tokens": self.max_tokens}
        if tools:
            body["tools"] = tools
        data = await asyncio.to_thread(self._post, body)
        u = data.get("usage") or {}
        self.usage.calls += 1
        self.usage.input += u.get("prompt_tokens", 0) or 0
        self.usage.output += u.get("completion_tokens", 0) or 0
        return data["choices"][0]["message"]

    def agent(self, system: str, tools: list[dict[str, Any]], run_tool: ToolRunner) -> Agent:
        return OpenAICompatAgent(self, system, tools, run_tool)


class OpenAICompatAgent(Agent):
    def __init__(self, model: OpenAICompatModel, system: str, tools: list[dict[str, Any]], run_tool: ToolRunner) -> None:
        self.model = model
        self.tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                        "parameters": t["schema"]}} for t in tools]
        self.run_tool = run_tool
        self.messages: list[dict[str, Any]] = [{"role": "system", "content": system}]

    async def send(self, text: str) -> str:
        self.messages.append({"role": "user", "content": text})
        for _ in range(25):
            msg = await self.model.create(self.messages, self.tools)
            self.messages.append({k: v for k, v in msg.items() if k in ("role", "content", "tool_calls")})
            calls = msg.get("tool_calls") or []
            if not calls:
                return (msg.get("content") or "").strip()
            for call in calls:
                fn = call.get("function", {})
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                out = await self.run_tool(fn.get("name", ""), args if isinstance(args, dict) else {})
                self.messages.append({"role": "tool", "tool_call_id": call.get("id", ""), "content": out})
        return "[too many tool calls in one turn]"


def load_model(spec: str, effort: str | None = None) -> Model:
    provider = spec.split(":", 1)[0]
    if provider == "anthropic":
        return AnthropicModel(spec, effort=effort)
    if provider == "openai":
        return OpenAICompatModel(spec)
    raise SystemExit(f"Unknown model provider in {spec!r}. Use anthropic:MODEL or openai:MODEL@URL.")
