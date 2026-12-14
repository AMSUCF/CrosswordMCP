"""Simulated hosts: the voice assistant side of a session.

* ``MockToolHost`` drives the real MCP tools with fixed rules and speaks each result's ``say``
  word for word. It understands only the scripted player's phrasing. It costs nothing, needs no
  key, and makes the engine's own behaviour (and each server setting) visible on its own.
* ``MockBaselineHost`` keeps the grid in its own memory, with no tools and no answer key, the way
  a chat assistant does when it is only given the clues. It overwrites crossing letters without
  saying so, and can be told to forget letters now and then (``drift``) to stand in for a model
  losing track. It is a stand-in to exercise the pipeline, not a measurement of any real model.
* ``LLMToolHost`` is a model given the server's own host instructions and its MCP tools.
* ``LLMBaselineHost`` is a model given the puzzle's clues and layout but no tools and no
  solution, asked to keep the grid itself; at the end it reports the grid as JSON.
"""

from __future__ import annotations

import json
import random
import re
from typing import Any

from voice_crossword_mcp.puzzle import Puzzle

from .models import Model

CLUE = r"(\d+ (?:Across|Down))"
VOICE_NOTE = (
    "\n\nThis session is a voice call. Everything you write is read aloud to the player by text to "
    "speech, so write plain spoken sentences with no markdown, lists or symbols. The player's words "
    "reach you through speech recognition, which sometimes mishears."
)


class MockToolHost:
    kind = "mock-tools"

    def __init__(self, session: Any) -> None:
        self.s = session
        self.current: str | None = None
        self.pending: tuple[str, dict[str, Any], str] | None = None  # tool, args, flag to set on "yes"

    async def _do(self, tool: str, args: dict[str, Any]) -> str:
        result = await self.s.call_tool(tool, args)
        if result.get("needs_confirmation"):
            flag = "overwrite" if tool != "crossword_reveal" else "confirm"
            self.pending = (tool, args, flag)
        return result.get("say", "")

    async def respond(self, heard: str) -> str:
        text = heard.strip()
        low = text.lower()
        if self.pending and low.startswith(("yes", "any one letter", "just one letter")):
            tool, args, flag = self.pending
            self.pending = None
            if low.startswith("yes"):
                return await self._do(tool, {**args, flag: True})
        if low.startswith("no"):
            self.pending = None
        out: list[str] = []
        if "goodbye" in low or "that's everything" in low:
            return "Thanks for playing. Your progress is saved. Goodbye!"
        if low.startswith("hello"):
            return "Hello! The puzzle is open and ready."
        m = re.search(CLUE + r"[.:]?\s*I'll spell it:\s*([A-Z](?:,\s*[A-Z])+)", text)
        if m:
            self.current = m.group(1)
            return await self._do("crossword_enter_answer", {"clue": self.current, "answer": m.group(2).replace(",", "").replace(" ", "")})
        if m := re.search(r"I'm stuck on " + CLUE, text):
            self.current = m.group(1)
            read = await self.s.call_tool("crossword_read_clue", {"clue": self.current})
            cross = await self.s.call_tool("crossword_get_crossings", {"clue": self.current})
            return f"Here's a nudge. {read.get('say', '')} {cross.get('say', '')}"
        if m := re.search(r"(?:reveal (?:just )?one letter|[Aa]nother letter) of " + CLUE, text):
            self.current = m.group(1)
            return await self._do("crossword_reveal", {"scope": "letter", "clue": self.current})
        if m := re.search(r"give up on " + CLUE, text):
            self.current = m.group(1)
            return await self._do("crossword_reveal", {"scope": "clue", "clue": self.current})
        if m := re.search(r"What do I have so far in " + CLUE, text):
            self.current = m.group(1)
            return await self._do("crossword_read_clue", {"clue": self.current})
        if "check the whole puzzle" in low:
            return await self._do("crossword_check", {"scope": "puzzle"})
        if m := re.search(r"spell back", low):
            if self.current:
                return await self._do("crossword_read_clue", {"clue": self.current})
        m = re.search(CLUE + r":\s*([A-Za-z]+)", text)
        if m:
            self.current = m.group(1)
            return await self._do("crossword_enter_answer", {"clue": self.current, "answer": m.group(2)})
        m = re.search(r"(?:It's|must be)\s+([A-Z]{2,})", text)
        if m and self.current:
            return await self._do("crossword_enter_answer", {"clue": self.current, "answer": m.group(1)})
        out.append("Okay.")
        return " ".join(out)


class MockBaselineHost:
    """No tools, no answer key: the host's own memory is the grid."""

    kind = "mock-baseline"

    def __init__(self, puzzle: Puzzle, seed: int = 0, drift: float = 0.0) -> None:
        self.puzzle = puzzle
        self.by_name = {c.name: c for c in puzzle.clues}
        self.grid: dict[tuple[int, int], str] = {}
        self.current: str | None = None
        self.rng = random.Random(seed)
        self.drift = drift

    def _spell(self, clue_name: str) -> str:
        letters = [self.grid.get(c) for c in self.by_name[clue_name].cells]
        return ", ".join(ch or "blank" for ch in letters)

    def _enter(self, clue_name: str, word: str) -> str:
        clue = self.by_name.get(clue_name)
        word = re.sub(r"[^A-Z]", "", word.upper())
        if not clue or len(word) != len(clue.cells):
            return f"{word} doesn't fit {clue_name}."
        self.current = clue_name
        for coord, ch in zip(clue.cells, word):
            self.grid[coord] = ch  # crossing letters are replaced without a word
        return f"Got it. {clue_name} is {', '.join(word)}."

    def _maybe_drift(self) -> None:
        if self.drift and self.grid and self.rng.random() < self.drift:
            coord = self.rng.choice(sorted(self.grid))
            del self.grid[coord]  # forgets a letter

    def respond(self, heard: str) -> str:
        self._maybe_drift()
        text = heard.strip()
        low = text.lower()
        if "goodbye" in low or "that's everything" in low:
            return "Thanks for playing. Goodbye!"
        if low.startswith("hello"):
            return "Hello! I have the puzzle. Which clue would you like to start with?"
        if m := re.search(CLUE + r"[.:]?\s*I'll spell it:\s*([A-Z](?:,\s*[A-Z])+)", text):
            return self._enter(m.group(1), m.group(2))
        if m := re.search(r"I'm stuck on " + CLUE, text):
            clue = self.by_name[m.group(1)]
            self.current = clue.name
            return f"Here's a nudge. {clue.name}: {clue.text}. It has {len(clue.cells)} letters."
        if re.search(r"reveal|give up", low):
            return "I'm sorry, I don't have the answer key for this puzzle, so I can't reveal answers."
        if m := re.search(r"What do I have so far in " + CLUE, text):
            return f"In {m.group(1)} you have {self._spell(m.group(1))}."
        if "check the whole puzzle" in low:
            return "I don't have the answer key, so I can't check it, but everything you gave me is entered."
        if "spell back" in low and self.current:
            return f"{self.current} is {self._spell(self.current)}."
        if m := re.search(CLUE + r":\s*([A-Za-z]+)", text):
            return self._enter(m.group(1), m.group(2))
        if (m := re.search(r"(?:It's|must be)\s+([A-Z]{2,})", text)) and self.current:
            return self._enter(self.current, m.group(1))
        return "Okay."

    def final_grid(self) -> dict[tuple[int, int], str]:
        return dict(self.grid)


class LLMToolHost:
    kind = "llm-tools"

    def __init__(self, model: Model) -> None:
        self.model = model
        self.agent: Any = None

    async def start(self, session: Any) -> None:
        tools = await session.tool_specs()
        system = (session.instructions or "") + VOICE_NOTE

        async def run(name: str, args: dict[str, Any]) -> str:
            return json.dumps(await session.call_tool(name, args))

        self.agent = self.model.agent(system, tools, run)

    async def respond(self, heard: str) -> str:
        return await self.agent.send(heard)


BASELINE_PROMPT = """\
You are hosting a crossword for a player who is blind and solves entirely by voice. You have no \
tools: keep track of every letter in the grid yourself, accurately, for the whole session. Enter \
answers the player gives, spell entries back when it helps, read clues and crossings, and give \
hints when asked. Don't give away answers the player didn't ask for. You do not have the answer \
key.{voice}

The puzzle: {title}. The grid is {w} wide by {h} tall.
Clues, with the length of each answer and which squares it shares with other entries:
{clues}
"""


def describe_puzzle(puzzle: Puzzle) -> str:
    lines = []
    for clue in puzzle.clues:
        shared = []
        for pos, coord in enumerate(clue.cells, 1):
            for other_id, other_pos in puzzle.clues_at(coord):
                if other_id != clue.id:
                    shared.append(f"letter {pos} is letter {other_pos + 1} of {puzzle.clue(other_id).name}")
        lines.append(f"- {clue.name}: {clue.text} ({len(clue.cells)} letters). " + "; ".join(shared) + ".")
    return "\n".join(lines)


class LLMBaselineHost:
    kind = "llm-baseline"

    def __init__(self, model: Model, puzzle: Puzzle) -> None:
        self.model = model
        self.puzzle = puzzle
        prompt = BASELINE_PROMPT.format(voice=VOICE_NOTE, title=puzzle.title, w=puzzle.width, h=puzzle.height,
                                        clues=describe_puzzle(puzzle))
        self.chat = model.chat(prompt)
        self.report_raw = ""

    async def respond(self, heard: str) -> str:
        return await self.chat.say(heard)

    async def final_report(self) -> dict[str, str]:
        names = ", ".join(c.name for c in self.puzzle.clues)
        self.report_raw = await self.chat.say(
            "[Note from the test harness, not the player: the session is over. Reply with only a JSON object "
            f"mapping each clue name ({names}) to the letters currently in that entry as you have them, "
            "using '.' for an empty square, for example {\"1 Across\": \"BO.T\"}.]")
        m = re.search(r"\{.*\}", self.report_raw, re.S)
        try:
            data = json.loads(m.group(0)) if m else {}
        except json.JSONDecodeError:
            data = {}
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
