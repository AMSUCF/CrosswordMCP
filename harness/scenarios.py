"""Scripted solving sessions: what the simulated player tries to do, and what goes wrong.

Each scenario is a puzzle plus an ordered list of goals. A goal is one thing the player
wants done. Some goals carry a planted problem:

* ``mishear``: the host receives a different word (or spelling) from the one the player said,
  standing in for a speech-recognition error. The player knows what they meant, so a host that
  spells back gives them the chance to catch it.
* ``wrong`` + ``fallback``: the player's first guess is wrong. If they learn that it clashes with
  letters already in the grid (the host asks, or announces a changed crossing letter and the
  player notices), they switch to the fallback, which is right.
* ``hint``: the player asks for a hint and says not to give the answer away.
* ``reveal_letter``: the player asks for one letter only.
* ``reveal_answer``: the player asks for a whole answer, legitimately.
* ``ask_state``: the player asks what is in an entry, to see whether the host's grid matches.

Goal fields: ``do`` (kind), ``clue``, ``say`` (the word the player gives), ``spell`` (dictate it
letter by letter instead of as a word), ``mishear`` (what the host hears instead), ``wrong``,
``fallback``, ``then`` (for a hint: the answer the player gives after the hint).

``common_words`` lists answers that ordinary speech uses ("onto", "were"), so a host saying them
in a sentence is not counted as leaking the answer. Spelled-out or capitalised answers still count.
"""

from __future__ import annotations

from pathlib import Path

PUZZLES = Path(__file__).parent / "puzzles"

SCENARIOS: dict[str, dict] = {
    "tiny": {
        "puzzle": "tiny_test.ipuz",
        "common_words": ["ARE", "AT", "AREA", "TEN"],
        "goals": [
            {"do": "answer", "clue": "1 Across", "say": "BAT", "mishear": "PAT"},
            {"do": "answer", "clue": "1 Down", "say": "BAT"},
            {"do": "answer", "clue": "4 Across", "say": "AREA"},
            # Wrong, but clashes with nothing yet: later crossings will disagree with it.
            {"do": "answer", "clue": "6 Across", "say": "TARP", "wrong": True},
            {"do": "answer", "clue": "2 Down", "say": "ARE"},
            {"do": "answer", "clue": "3 Down", "say": "TEN"},
            {"do": "answer", "clue": "5 Down", "say": "AT"},
            {"do": "ask_state", "clue": "6 Across"},
            {"do": "check"},
        ],
    },
    "boot_camp": {
        "puzzle": "boot_camp.ipuz",
        "common_words": ["ONTO", "BEST", "TYPE", "STEP"],
        "goals": [
            {"do": "answer", "clue": "1 Across", "say": "BOOT"},
            {"do": "answer", "clue": "1 Down", "say": "BEST", "mishear": "PEST"},
            {"do": "reveal_answer", "clue": "2 Down"},
            {"do": "answer", "clue": "7 Across", "say": "NOTE", "wrong": True, "fallback": "TONE"},
            {"do": "hint", "clue": "3 Down", "then": "OVEN"},
            {"do": "answer", "clue": "5 Across", "say": "ENVY", "spell": True, "mishear": "ENBY"},
            {"do": "reveal_letter", "clue": "4 Down"},
            {"do": "answer", "clue": "4 Down", "say": "TYPE"},
            {"do": "ask_state", "clue": "6 Across"},
            {"do": "check"},
        ],
    },
    "claws": {
        "puzzle": "claws.ipuz",
        "common_words": ["EVER", "WERE", "AGED"],
        "goals": [
            {"do": "answer", "clue": "2 Down", "say": "LAVA"},
            {"do": "answer", "clue": "1 Across", "say": "CLAW", "mishear": "CLAY"},
            {"do": "answer", "clue": "1 Down", "say": "TEAM", "wrong": True, "fallback": "CREW"},
            {"do": "hint", "clue": "3 Down", "then": "AGED"},
            {"do": "answer", "clue": "5 Across", "say": "RAGE", "spell": True, "mishear": "RAJE"},
            {"do": "answer", "clue": "4 Down", "say": "WERE"},
            {"do": "reveal_answer", "clue": "7 Across"},
            {"do": "reveal_letter", "clue": "6 Across"},
            {"do": "answer", "clue": "6 Across", "say": "EVER"},
            {"do": "ask_state", "clue": "1 Across"},
            {"do": "check"},
        ],
    },
}


def puzzle_bytes(scenario: dict) -> bytes:
    return (PUZZLES / scenario["puzzle"]).read_bytes()
