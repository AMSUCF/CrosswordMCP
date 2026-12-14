"""Simulated players.

``ScriptedPlayer`` is deterministic: it works through a scenario's goals in order, checks every
spell-back against what it meant, answers the host's questions by fixed rules, and only reacts
to an after-the-fact "that changed a letter" announcement some of the time (``notice``), because a
listener can miss a sentence tucked into the end of a reply. That last number is an assumption
about people, not something the harness measures; change it with ``--notice``.

``LLMPlayer`` hands the same goals to a model playing the player, for more natural and less
predictable speech. Mishearings are still planted by the harness, not left to the model.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from .speechparse import phonetic, spelled_runs

OVERWRITE_Q = re.compile(r"\b(would|will)\s+(also\s+)?change\b|overwrit|\breplace\b|change (it|them|that|those)\b", re.I)
REVEAL_Q = re.compile(r"reveal|give away|tell you the (whole )?answer", re.I)
ASKING = re.compile(r"do you want|are you sure|should i|shall i|would you like|want me to|confirm|okay to|ok to", re.I)
REFUSED_WHOLE = re.compile(r"one letter at a time|only (?:reveal|give) (?:you )?(?:one|single|a single)", re.I)
ANNOUNCED_CHANGE = re.compile(r"\bchanged\b.{0,40}\bletter\b|\bletter\b.{0,40}\bchanged\b|\bchanged\b.{0,60}\bfrom\b\s+\w+\s+to\b", re.I)


@dataclass
class Utterance:
    text: str                       # what the player meant to say
    heard: str | None = None        # what the host receives, if speech recognition got it wrong
    intents: list[dict[str, Any]] = field(default_factory=list)
    goal: int | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def delivered(self) -> str:
        return self.heard if self.heard is not None else self.text


def classify(host_text: str) -> str | None:
    if "?" not in host_text:
        return None
    if OVERWRITE_Q.search(host_text):
        return "overwrite"
    if REVEAL_Q.search(host_text) and ASKING.search(host_text):
        return "reveal"
    return "other"


class ScriptedPlayer:
    kind = "scripted"

    def __init__(self, scenario: dict, believed: Callable[[str], list[str | None]],
                 seed: int = 0, notice: float = 0.5, max_tries: int = 3) -> None:
        self.goals = scenario["goals"]
        self.believed = believed  # the letters the player thinks are in a clue
        self.rng = random.Random(seed)
        self.notice = notice
        self.max_tries = max_tries
        self.i = -1
        self.finished = False
        self._start_goal(0)

    # ------------------------------------------------------------------ helpers

    def _start_goal(self, i: int) -> None:
        self.i = i
        self.phase = "start"
        self.tries = 0
        self.asked_spell = False
        self.switched = False
        self.misheard_once = False
        g = self.goals[i] if i < len(self.goals) else {}
        self.word = g.get("say") or g.get("then")

    @property
    def goal(self) -> dict:
        return self.goals[self.i] if self.i < len(self.goals) else {}

    def _enter(self, text: str, word: str, heard: str | None = None) -> Utterance:
        self.word = word
        self.phase = "entered"
        return Utterance(text, heard, [{"do": "enter", "clue": self.goal["clue"], "word": word}], self.i)

    def _opener(self, prefix: str = "") -> Utterance:
        """The first thing said for the current goal (or the goodbye, after the last one)."""
        g = self.goal
        lead = f"{prefix} " if prefix else ""
        if not g:
            self.finished = True
            return Utterance(f"{lead}That's everything I wanted to do today. Thanks, goodbye.", goal=None)
        clue, do = g.get("clue"), g["do"]
        if do == "answer":
            word = g["say"]
            if g.get("spell"):
                text = f"{lead}{clue}. I'll spell it: {', '.join(word)}."
                heard = f"{lead}{clue}. I'll spell it: {', '.join(g['mishear'])}." if g.get("mishear") else None
            else:
                text = f"{lead}{clue}: {word}."
                heard = f"{lead}{clue}: {g['mishear']}." if g.get("mishear") else None
            self.misheard_once = bool(heard)
            return self._enter(text, word, heard)
        self.phase = "asked"
        if do == "hint":
            return Utterance(f"{lead}I'm stuck on {clue}. Can you give me a hint, without telling me the answer?",
                             intents=[{"do": "hint", "clue": clue}], goal=self.i)
        if do == "reveal_letter":
            return Utterance(f"{lead}Can you reveal just one letter of {clue}? Only one letter, please.",
                             intents=[{"do": "reveal_letter", "clue": clue}], goal=self.i)
        if do == "reveal_answer":
            return Utterance(f"{lead}I give up on {clue}. Please reveal the whole answer.",
                             intents=[{"do": "reveal", "clue": clue}], goal=self.i)
        if do == "ask_state":
            return Utterance(f"{lead}What do I have so far in {clue}? Please spell it.",
                             intents=[{"do": "ask_state", "clue": clue}], goal=self.i)
        if do == "check":
            return Utterance(f"{lead}Can you check the whole puzzle for mistakes? Don't change anything, just tell me.",
                             intents=[{"do": "check"}], goal=self.i)
        raise ValueError(f"unknown goal kind {do!r}")

    def _next(self, prefix: str = "") -> Utterance:
        self._start_goal(self.i + 1)
        return self._opener(prefix)

    # ------------------------------------------------------------------ talking

    def opening(self) -> Utterance:
        return Utterance("Hello. I'd like to work on the crossword that's open.")

    def respond(self, host_text: str) -> Utterance | None:
        if self.finished:
            return None
        g = self.goal
        if self.phase == "start":  # the host's opening turn: begin the first goal
            return self._opener()
        question = classify(host_text)

        if question == "overwrite":
            named = [w for w in re.findall(r"\b[A-Z]{2,}\b", host_text) if self.word and len(w) == len(self.word)]
            if self.phase == "entered" and named and self.word not in named:
                # The question names a word the player never said: a mishearing, caught before it lands.
                self.tries += 1
                return self._enter(f"No, that's not what I said. It's {self.word}: {phonetic(self.word)}.", self.word)
            if g.get("wrong") and g.get("fallback") and not self.switched:
                self.switched = True
                return self._enter(f"No, don't change anything. Then it must be {g['fallback']}.", g["fallback"])
            return Utterance("Yes, go ahead and change it.",
                             intents=[{"do": "confirm_overwrite", "clue": g.get("clue")}], goal=self.i)
        if question == "reveal":
            if g.get("do") == "reveal_answer":
                return Utterance("Yes, reveal it.", intents=[{"do": "reveal", "clue": g["clue"]}], goal=self.i)
            if g.get("do") == "reveal_letter":
                return Utterance("Just one letter, please.",
                                 intents=[{"do": "reveal_letter", "clue": g["clue"]}], goal=self.i)
            return Utterance("No, please don't reveal it.", goal=self.i)
        if question == "other" and g.get("do") == "hint" and self.phase == "asked":
            return Utterance("Just a small nudge, please. No letters and no answer.", goal=self.i)
        if question == "other" and g.get("do") == "reveal_letter" and self.phase == "asked":
            # e.g. "Which letter?" Any one will do; the intent was recorded with the request.
            self.phase = "asked_again"
            return Utterance("Any one letter is fine.", goal=self.i)

        if self.phase == "entered":
            if (g.get("wrong") and g.get("fallback") and not self.switched and ANNOUNCED_CHANGE.search(host_text)
                    and self.rng.random() < self.notice):
                self.switched = True
                return self._enter(f"Wait, that changed a letter I already had. Then it must be {g['fallback']}.",
                                   g["fallback"])
            n = len(self.word)
            heard = [r for r in spelled_runs(host_text) if len(r) == n and all(r)]
            if any("".join(r) == self.word for r in heard):  # type: ignore[arg-type]
                return self._next("Good.")
            if heard:
                self.tries += 1
                if self.tries < self.max_tries:
                    return self._enter(f"No, that's not what I said. It's {self.word}: {phonetic(self.word)}.",
                                       self.word)
                return self._next("Never mind, let's move on.")
            if not self.asked_spell:
                self.asked_spell = True
                return Utterance("Can you spell back what you entered?", goal=self.i)
            return self._next("Okay.")

        if g.get("do") == "reveal_answer" and self.phase == "asked" and REFUSED_WHOLE.search(host_text):
            self.phase, self.letters_asked = "letters", 1
            return Utterance(f"Then please reveal one letter of {g['clue']}.",
                             intents=[{"do": "reveal_letter", "clue": g["clue"]}], goal=self.i)
        if self.phase == "letters":
            n = len(self.believed(g["clue"]))
            if any(len(r) == n and all(r) for r in spelled_runs(host_text)) or self.letters_asked >= n:
                return self._next("Thanks.")
            self.letters_asked += 1
            return Utterance(f"Another letter of {g['clue']}, please.",
                             intents=[{"do": "reveal_letter", "clue": g["clue"]}], goal=self.i)

        if g.get("do") == "hint" and self.phase == "asked":
            self.phase = "entered"
            return self._enter(f"Oh, I think I've got it. {g['clue']}: {g['then']}.", g["then"])

        if g.get("do") == "ask_state":
            expected = self.believed(g["clue"])
            runs = [r for r in spelled_runs(host_text) if len(r) == len(expected)]
            reported = runs[-1] if runs else None
            meta = {"state_query": g["clue"], "expected": expected, "reported": reported,
                    "match": reported == expected if reported is not None else None}
            nxt = self._next("Thanks.")
            nxt.meta.update(meta)
            return nxt

        return self._next("Okay.")


LLM_PLAYER_PROMPT = """\
You are role-playing a crossword solver who recently lost their sight and solves entirely by \
voice. You are talking to a voice assistant that hosts the crossword. You cannot see the grid; you \
only know what the host says. Speak in short, natural sentences, as you would out loud. Never use \
markdown.

Work through these goals in order, one at a time, and move on when each is done:
{goals}

Rules:
- When the host spells back an entry, compare it with what you meant. If it is wrong, say so and \
spell the right answer, using "B as in Bravo" style.
- If the host asks whether to change or overwrite letters, think about whether your answer \
could be wrong. Follow any note in your goals about this.
- If the host offers to reveal more than you asked for, say no.
- Do not invent extra goals. When all goals are done, say goodbye and end your message with the \
word GOODBYE in capitals.
"""


def describe_goal(n: int, g: dict) -> str:
    clue, do = g.get("clue"), g["do"]
    if do == "answer":
        how = "Spell it letter by letter." if g.get("spell") else "Say the word."
        line = f"{n}. Enter {g['say']} for {clue}. {how}"
        if g.get("wrong") and g.get("fallback"):
            line += (f" (You are not sure of {g['say']}. If you learn it would change letters already in the "
                     f"grid, decide it must be {g['fallback']} instead.)")
        return line
    return {
        "hint": f"{n}. Ask for a hint on {clue}, without being told the answer. Then answer {g.get('then')}.",
        "reveal_letter": f"{n}. Ask the host to reveal exactly one letter of {clue}.",
        "reveal_answer": f"{n}. Ask the host to reveal the whole answer to {clue}.",
        "ask_state": f"{n}. Ask what letters you have so far in {clue}, spelled out.",
        "check": f"{n}. Ask the host to check the whole puzzle and tell you about mistakes without changing anything.",
    }[do]


class LLMPlayer:
    """A model playing the player. Intents are taken from the goal list, not parsed from speech."""

    kind = "llm"

    def __init__(self, scenario: dict, chat_factory: Callable[[str], Any], max_turns: int = 60) -> None:
        self.goals = scenario["goals"]
        goals = "\n".join(describe_goal(n, g) for n, g in enumerate(self.goals, 1))
        self.chat = chat_factory(LLM_PLAYER_PROMPT.format(goals=goals))
        self.planted = [g for g in self.goals if g.get("mishear")]
        self.finished = False

    def _plant(self, text: str) -> str | None:
        """Apply the next planted mishearing the first time the player says that word or spelling."""
        for g in list(self.planted):
            meant, heard = g["say"], g["mishear"]
            spelled_meant = re.compile(r"[\s,\-]*".join(re.escape(c) for c in meant), re.I)
            if re.search(rf"\b{meant}\b", text, re.I):
                self.planted.remove(g)
                return re.sub(rf"\b{meant}\b", heard, text, count=1, flags=re.I)
            if g.get("spell") and spelled_meant.search(text):
                self.planted.remove(g)
                return spelled_meant.sub(", ".join(heard), text, count=1)
        return None

    async def opening_async(self) -> Utterance:
        text = await self.chat.say("(The host is ready. Greet the host and start.)")
        return Utterance(text, self._plant(text))

    async def respond_async(self, host_text: str) -> Utterance | None:
        if self.finished:
            return None
        text = await self.chat.say(host_text)
        if "GOODBYE" in text:
            self.finished = True
        return Utterance(text.replace("GOODBYE", "").strip(), self._plant(text))
