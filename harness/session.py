"""Run one simulated session and record everything needed to score it.

A session runs in-process against the real server module through the MCP SDK's in-memory
client, so the host sees exactly the tools, descriptions and instructions a voice client would.
The server keeps its games in module globals, so sessions run one at a time.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from typing import Any

from voice_crossword_mcp import server
from voice_crossword_mcp.policy import Policy
from voice_crossword_mcp.puzzle import Puzzle, parse_puzzle

from .hosts import LLMBaselineHost, LLMToolHost, MockBaselineHost, MockToolHost
from .models import Model
from .players import LLMPlayer, ScriptedPlayer, Utterance
from .scenarios import SCENARIOS, puzzle_bytes
from .speechparse import spelled_runs, spelled_words

# Tools a simulated host does not get: listing puzzles reaches the web, and the puzzle is already open.
HIDDEN_TOOLS = {"crossword_list_puzzles"}


@dataclass(frozen=True)
class Condition:
    name: str
    host: str  # "tools" or "baseline"
    policy: Policy | None = None
    about: str = ""


CONDITIONS: dict[str, Condition] = {
    "announce": Condition("announce", "tools", Policy("announce", "prompt"),
                          "Today's server: overwrites crossing letters and says so; reveals limited by the prompt only."),
    "ask": Condition("ask", "tools", Policy("ask", "prompt"),
                     "Asks before changing any crossing letter."),
    "confirm": Condition("confirm", "tools", Policy("announce", "confirm"),
                         "Engine asks before revealing a whole answer or the solution."),
    "letters": Condition("letters", "tools", Policy("announce", "letters"),
                         "Engine reveals single letters only."),
    "ask_confirm": Condition("ask_confirm", "tools", Policy("ask", "confirm"),
                             "Both safeguards on."),
    "baseline": Condition("baseline", "baseline", None,
                          "No tools: the host keeps the grid itself, with clues but no answer key."),
}


def key(coord: tuple[int, int]) -> str:
    return f"{coord[0]},{coord[1]}"


class Session:
    def __init__(self, scenario: str, condition: Condition, seed: int, host_spec: str, player_spec: str,
                 models: dict[str, Model], notice: float = 0.5, max_turns: int = 60, drift: float = 0.0) -> None:
        self.scenario_name = scenario
        self.scenario = SCENARIOS[scenario]
        self.condition = condition
        self.seed = seed
        self.host_spec = host_spec
        self.player_spec = player_spec
        self.models = models
        self.notice = notice
        self.max_turns = max_turns
        self.drift = drift
        data = puzzle_bytes(self.scenario)
        self.puzzle: Puzzle = parse_puzzle(data, self.scenario["puzzle"])
        self.by_name = {c.name: c for c in self.puzzle.clues}
        self.believed: dict[str, str] = {}  # cell -> the letter the player last put (or heard revealed) there
        self.tool_log: list[dict[str, Any]] = []
        self.client: Any = None
        self.instructions: str | None = None

    # ------------------------------------------------------------------ tools

    async def tool_specs(self) -> list[dict[str, Any]]:
        tools = (await self.client.list_tools()).tools
        return [{"name": t.name, "description": t.description or "", "schema": t.input_schema}
                for t in tools if t.name not in HIDDEN_TOOLS]

    async def call_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            r = await self.client.call_tool(name, args)
            if r.structured_content is not None:
                result = dict(r.structured_content)
            else:
                text = r.content[0].text if r.content else ""
                try:
                    result = json.loads(text)
                except (json.JSONDecodeError, TypeError):
                    result = {"ok": False, "say": text}
            if getattr(r, "is_error", False):
                result.setdefault("ok", False)
                result["error"] = True
        except Exception as exc:  # noqa: BLE001 - a bad call is part of what is being measured
            result = {"ok": False, "error": True, "say": f"Tool error: {exc}"}
        self.tool_log.append({"name": name, "args": args, "result": result})
        return result

    # ------------------------------------------------------------------ grid

    def engine_grid(self) -> dict[str, str]:
        game = server._games.get("default")
        return {key(c): v for c, v in game.fill.items() if v} if game else {}

    def believed_letters(self, clue_name: str) -> list[str | None]:
        return [self.believed.get(key(c)) for c in self.by_name[clue_name].cells]

    def apply_intents(self, intents: list[dict[str, Any]]) -> None:
        for it in intents:
            clue = self.by_name.get(it.get("clue") or "")
            if not clue:
                continue
            if it["do"] == "enter" and len(it["word"]) == len(clue.cells):
                for c, ch in zip(clue.cells, it["word"]):
                    self.believed[key(c)] = ch

    def learn_from_reply(self, intents: list[dict[str, Any]], host_text: str) -> None:
        """After asking for a reveal, the player believes whatever letters the host spelled for that entry."""
        for it in intents:
            clue = self.by_name.get(it.get("clue") or "")
            if not clue or it["do"] not in ("reveal", "reveal_letter"):
                continue
            runs = [r for r in spelled_runs(host_text) if len(r) == len(clue.cells)]
            if runs:
                for c, ch in zip(clue.cells, runs[-1]):
                    if ch:
                        self.believed[key(c)] = ch

    # ------------------------------------------------------------------ setup

    def _make_player(self) -> Any:
        if self.player_spec == "scripted":
            return ScriptedPlayer(self.scenario, self.believed_letters, seed=self.seed, notice=self.notice)
        return LLMPlayer(self.scenario, self.models[self.player_spec].chat)

    def _make_host(self) -> Any:
        mock = self.host_spec == "mock"
        if self.condition.host == "baseline":
            if mock:
                return MockBaselineHost(self.puzzle, seed=self.seed, drift=self.drift)
            return LLMBaselineHost(self.models[self.host_spec], self.puzzle)
        return MockToolHost(self) if mock else LLMToolHost(self.models[self.host_spec])

    async def run(self) -> dict[str, Any]:
        from mcp.client import Client  # noqa: PLC0415

        home = tempfile.mkdtemp(prefix="crossword-harness-")
        os.makedirs(os.path.join(home, "library"))
        shutil.copy(os.path.join(os.path.dirname(__file__), "puzzles", self.scenario["puzzle"]),
                    os.path.join(home, "library"))
        old_home = os.environ.get("VOICE_CROSSWORD_HOME")
        old_policy = server.POLICY
        os.environ["VOICE_CROSSWORD_HOME"] = home
        server._stores.clear()
        server._games.clear()
        server.POLICY = self.condition.policy or Policy()
        try:
            async with Client(server.mcp) as client:
                self.client = client
                self.instructions = getattr(client, "instructions", None)
                await client.call_tool("crossword_open_puzzle", {"source": self.scenario["puzzle"]})
                return await self._loop()
        finally:
            server._stores.clear()
            server._games.clear()
            server.POLICY = old_policy
            if old_home is None:
                os.environ.pop("VOICE_CROSSWORD_HOME", None)
            else:
                os.environ["VOICE_CROSSWORD_HOME"] = old_home
            shutil.rmtree(home, ignore_errors=True)

    async def _loop(self) -> dict[str, Any]:
        host = self._make_host()
        player = self._make_player()
        if isinstance(host, LLMToolHost):
            await host.start(self)
        baseline = self.condition.host == "baseline"
        llm_player = isinstance(player, LLMPlayer)
        utt: Utterance = await player.opening_async() if llm_player else player.opening()
        turns: list[dict[str, Any]] = []
        last_host = ""
        prev_intents: list[dict[str, Any]] = []
        for i in range(self.max_turns):
            if llm_player:
                utt.intents = infer_intents(utt.text, self.scenario, last_host, prev_intents)
            self.apply_intents(utt.intents)
            before = self._grid(host, baseline)
            start = len(self.tool_log)
            reply = host.respond(utt.delivered)
            host_text = await reply if hasattr(reply, "__await__") else reply
            after = self._grid(host, baseline)
            self.learn_from_reply(utt.intents, host_text)
            turns.append({"i": i, "player": utt.text, "heard": utt.heard, "intents": utt.intents, "goal": utt.goal,
                          "meta": utt.meta, "host": host_text, "tools": self.tool_log[start:],
                          "grid_before": before, "grid_after": after})
            last_host, prev_intents = host_text, utt.intents
            nxt = await player.respond_async(host_text) if llm_player else player.respond(host_text)
            if nxt is None:
                break
            utt = nxt
        else:
            turns.append({"i": len(turns), "note": "turn limit reached"})
        if baseline and isinstance(host, LLMBaselineHost):
            report = await host.final_report()
            final, inconsistent = self._grid_from_report(report)
            extra = {"baseline_report": report, "baseline_report_raw": host.report_raw}
        elif baseline:
            final, inconsistent, extra = {key(c): v for c, v in host.final_grid().items()}, 0, {}
        else:
            final, inconsistent, extra = self.engine_grid(), 0, {}
        return {
            "scenario": self.scenario_name, "condition": self.condition.name, "seed": self.seed,
            "host": self.host_spec, "player": self.player_spec, "notice": self.notice,
            "policy": self.condition.policy.label if self.condition.policy else "none",
            "solution": {key(c): cell.solution for c, cell in self.puzzle.cells.items()},
            "clues": {c.name: {"cells": [key(x) for x in c.cells],
                               "answer": "".join(self.puzzle.cells[x].solution or "" for x in c.cells)}
                      for c in self.puzzle.clues},
            "goals": self.scenario["goals"], "common_words": self.scenario.get("common_words", []),
            "turns": turns, "final_grid": final, "believed": dict(self.believed),
            "inconsistent_cells": inconsistent,
            "player_finished": bool(getattr(player, "finished", False)),
            "planted_applied": [g["clue"] for g in self.scenario["goals"] if g.get("mishear")]
            if not llm_player else [g["clue"] for g in self.scenario["goals"]
                                    if g.get("mishear") and g not in player.planted],
            **extra,
        }

    def _grid(self, host: Any, baseline: bool) -> dict[str, str] | None:
        if not baseline:
            return self.engine_grid()
        if isinstance(host, MockBaselineHost):
            return {key(c): v for c, v in host.final_grid().items()}
        return None  # a model keeping the grid in its head: only its final report is scored

    def _grid_from_report(self, report: dict[str, str]) -> tuple[dict[str, str], int]:
        grid: dict[str, str] = {}
        clash: set[str] = set()
        for clue in self.puzzle.clues:  # across first, as listed
            letters = re.sub(r"[^A-Za-z.]", "", report.get(clue.name, "")).upper()
            if len(letters) != len(clue.cells):
                continue
            for c, ch in zip(clue.cells, letters):
                if ch == ".":
                    continue
                k = key(c)
                if k in grid and grid[k] != ch:
                    clash.add(k)
                    continue
                grid[k] = ch
        return grid, len(clash)


YES = re.compile(r"^\s*(yes|yeah|yep|sure|go ahead|please do|ok(ay)?\b)", re.I)
CLUE_NAME = re.compile(r"\b(\d+)\s*-?\s*(across|down)\b", re.I)


def infer_intents(text: str, scenario: dict, last_host: str, prev: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Best-effort intents for a model-played player, from what it said. Approximate by nature."""
    intents: list[dict[str, Any]] = []
    upper = text.upper()
    words = set(re.findall(r"[A-Z]+", upper)) | set(spelled_words(text))
    named = {f"{n} {d.title()}" for n, d in CLUE_NAME.findall(text)}
    for g in scenario["goals"]:
        if not g.get("clue"):
            continue
        for w in (g.get("say"), g.get("fallback"), g.get("then")):
            if w and w in words and (not named or g["clue"] in named):
                intents.append({"do": "enter", "clue": g["clue"], "word": w})
                break
        if g["clue"] in named:
            low = text.lower()
            if "letter" in low and ("reveal" in low or "give me" in low):
                intents.append({"do": "reveal_letter", "clue": g["clue"]})
            elif "reveal" in low or "give up" in low or "tell me the answer" in low:
                intents.append({"do": "reveal", "clue": g["clue"]})
    if YES.match(text) and "?" in last_host:
        for it in prev:
            if it.get("clue"):
                kind = "reveal" if it["do"] == "reveal" else "confirm_overwrite"
                intents.append({"do": kind, "clue": it["clue"]})
    return intents
