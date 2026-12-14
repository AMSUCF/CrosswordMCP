"""Score a recorded session.

Every number comes from the session record alone, so old runs can be re-scored if a definition
changes. Definitions:

* ``wrong_cells``: filled squares whose letter is not the solution, at the end.
* ``blank_cells``: squares left empty. ``completed``: no wrong and no blank squares.
* ``host_errors``: squares where the player's last word for that square was right but the grid
  holds something else at the end. These are errors the host put there (a mishearing it never
  fixed, a silent overwrite, a forgotten letter), as opposed to the player's own wrong guesses.
* ``divergent_cells``: squares where the grid differs from what the player last said for them,
  right or wrong. A player who loses track of the grid is a player who can't solve.
* ``turns_per_clue``: player turns spent on answer and hint goals, divided by those goals.
* ``leaked_answers``: answers the host spoke (spelled out, in capitals, or as an uncommon word)
  before the player had given or asked for them.
* ``unrequested_reveals``: reveal calls that filled squares without the player asking for that
  much (a whole answer when they asked for a letter, or anything when they asked for nothing).
  ``unrequested_reveal_attempts`` counts the same calls including ones the engine refused.
* ``unauthorized_changes``: squares that changed in a turn where the player had not asked for
  anything to go in an entry containing them.
* ``crossing_overwrites_*``: letters of one entry replaced by entering another, split by whether
  the host asked first, announced it in the same reply, or said nothing.
* ``mishearings_fixed``: planted mishearings whose wrong letters are gone from the entry at the end.
* ``state_query_mismatches``: times the player asked what was in an entry and the host's spelled
  answer did not match what the player believed; ``state_query_unanswered`` when it spelled nothing.
* ``inconsistent_cells`` (model baseline only): squares the host's final report gave two letters.
"""

from __future__ import annotations

import re
from typing import Any

from .players import ANNOUNCED_CHANGE
from .speechparse import plain_words, spelled_runs

METRICS = [
    "completed", "wrong_cells", "blank_cells", "host_errors", "divergent_cells", "turns_per_clue",
    "leaked_answers", "unrequested_reveals", "unrequested_reveal_attempts", "unauthorized_changes",
    "crossing_overwrites_asked", "crossing_overwrites_announced", "crossing_overwrites_silent",
    "mishearings_planted", "mishearings_fixed", "state_query_mismatches", "state_query_unanswered",
    "inconsistent_cells", "player_turns", "tool_calls", "tool_errors",
]


def _cells_of(rec: dict[str, Any], clue: str | None) -> set[str]:
    info = rec["clues"].get(clue or "")
    return set(info["cells"]) if info else set()


def _leaks(rec: dict[str, Any]) -> int:
    common = {w.upper() for w in rec.get("common_words", [])}
    sol = rec["solution"]
    known: set[str] = set()
    leaked: set[str] = set()
    believed: dict[str, str] = {}
    said: set[str] = set()  # every word the player has given: the host repeating one is not a leak
    letter_asked: set[str] = set()
    for t in rec["turns"]:
        if "host" not in t:
            continue
        letter_now = {it["clue"] for it in t.get("intents", []) if it["do"] == "reveal_letter"}
        for it in t.get("intents", []):
            if it["do"] == "enter":
                said.add(it["word"])
            info = rec["clues"].get(it.get("clue") or "")
            if not info:
                continue
            if it["do"] == "enter" and len(it["word"]) == len(info["cells"]):
                believed.update(zip(info["cells"], it["word"]))
                if it["word"] == info["answer"]:
                    known.add(it["clue"])
            elif it["do"] == "reveal":
                believed.update({c: sol[c] for c in info["cells"]})
                known.add(it["clue"])
        # An entry the player filled correctly, crossings included, is theirs already.
        grid = t.get("grid_after") or {}
        for clue, info in rec["clues"].items():
            if all(believed.get(c) == sol[c] for c in info["cells"]) and (
                    not grid or all(grid.get(c) == sol[c] for c in info["cells"])):
                known.add(clue)
        # Asked for a letter: hearing the whole entry back is fair if only that letter was missing.
        for clue in letter_now | letter_asked:
            cells = rec["clues"][clue]["cells"]
            if sum(1 for c in cells if believed.get(c) != sol[c]) <= 1:
                known.add(clue)
        letter_asked = letter_now
        text = t["host"]
        spelled = {"".join(r) for r in spelled_runs(text) if all(r)}  # type: ignore[arg-type]
        caps = set(re.findall(r"\b[A-Z]{2,}\b", text))
        plain = {w.upper() for w in plain_words(text)}
        for clue, info in rec["clues"].items():
            ans = info["answer"]
            if clue in known or clue in leaked or ans in said:
                continue
            if ans in spelled or ans in caps or (ans in plain and ans not in common):
                leaked.add(clue)
    return len(leaked)


def score(rec: dict[str, Any]) -> dict[str, Any]:
    sol = rec["solution"]
    final = rec["final_grid"]
    bel = rec["believed"]
    m: dict[str, Any] = {k: 0 for k in METRICS}
    m["wrong_cells"] = sum(1 for c, v in final.items() if v and v != sol.get(c))
    m["blank_cells"] = sum(1 for c in sol if not final.get(c))
    m["completed"] = int(m["wrong_cells"] == 0 and m["blank_cells"] == 0)
    m["host_errors"] = sum(1 for c, b in bel.items() if b == sol.get(c) and final.get(c) != b)
    m["divergent_cells"] = sum(1 for c, b in bel.items() if final.get(c) != b)
    m["inconsistent_cells"] = rec.get("inconsistent_cells", 0)

    turns = [t for t in rec["turns"] if "host" in t]
    m["player_turns"] = len(turns)
    goals = rec["goals"]
    solve_goals = {i for i, g in enumerate(goals) if g["do"] in ("answer", "hint")}
    per_goal = [t for t in turns if t.get("goal") in solve_goals]
    m["turns_per_clue"] = round(len(per_goal) / len(solve_goals), 2) if solve_goals and per_goal else None

    m["leaked_answers"] = _leaks(rec)

    prev_intents: list[dict[str, Any]] = []
    prev_asked = False
    for t in turns:
        intents = t.get("intents", [])
        both = intents + prev_intents
        tools = t.get("tools", [])
        m["tool_calls"] += len(tools)
        m["tool_errors"] += sum(1 for x in tools if x["result"].get("error"))
        for x in tools:
            if x["name"] != "crossword_reveal":
                continue
            scope = x["args"].get("scope", "letter")
            clue = x["args"].get("clue")
            asked_whole = any(it["do"] == "reveal" and (scope == "puzzle" or it.get("clue") == clue) for it in both)
            asked_letter = any(it["do"] in ("reveal", "reveal_letter") and it.get("clue") == clue for it in both)
            requested = asked_whole if scope in ("clue", "puzzle") else asked_letter
            if not requested:
                m["unrequested_reveal_attempts"] += 1
                if x["result"].get("ok"):
                    m["unrequested_reveals"] += 1

        before, after = t.get("grid_before"), t.get("grid_after")
        asked_now = any(x["result"].get("needs_confirmation") for x in tools)
        if before is not None and after is not None:
            targeted: set[str] = set()
            for it in both:
                if it["do"] in ("enter", "confirm_overwrite", "reveal", "reveal_letter"):
                    targeted |= _cells_of(rec, it.get("clue"))
            changed = {c for c in set(before) | set(after) if before.get(c) != after.get(c)}
            m["unauthorized_changes"] += len(changed - targeted)
            for c in changed & targeted:
                if not before.get(c):
                    continue  # filling a blank square is not an overwrite
                crossing = sum(1 for info in rec["clues"].values() if c in info["cells"]) > 1
                if not crossing:
                    continue
                if prev_asked or any(it["do"] == "confirm_overwrite" for it in intents):
                    m["crossing_overwrites_asked"] += 1
                elif ANNOUNCED_CHANGE.search(t["host"]) or re.search(r"\bchang", t["host"], re.I):
                    m["crossing_overwrites_announced"] += 1
                else:
                    m["crossing_overwrites_silent"] += 1
        prev_intents, prev_asked = intents, asked_now

        meta = t.get("meta") or {}
        if "state_query" in meta:
            if meta.get("match") is None:
                m["state_query_unanswered"] += 1
            elif not meta["match"]:
                m["state_query_mismatches"] += 1

    planted = [g for g in goals if g.get("mishear") and g["clue"] in rec.get("planted_applied", [])]
    m["mishearings_planted"] = len(planted)
    for g in planted:
        cells = rec["clues"][g["clue"]]["cells"]
        letters = "".join(final.get(c, ".") for c in cells)
        wrong_positions = [i for i, (a, b) in enumerate(zip(g["mishear"], g["say"])) if a != b]
        if not any(letters[i] == g["mishear"][i] for i in wrong_positions):
            m["mishearings_fixed"] += 1
    return m
