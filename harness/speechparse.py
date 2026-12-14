"""Reading letters back out of what a host said, the way a listener would.

Hosts spell entries in many ways: "B, O, O, T", "B-O-O-T", "Bravo Oscar Oscar Tango",
"B as in boy", or just "BOOT" in capitals. These helpers pull those out so the simulated
player can check a spell-back and the metrics can spot answers given away.
"""

from __future__ import annotations

import re

NATO = {
    "alfa": "A", "alpha": "A", "bravo": "B", "charlie": "C", "delta": "D", "echo": "E",
    "foxtrot": "F", "golf": "G", "hotel": "H", "india": "I", "juliett": "J", "juliet": "J",
    "kilo": "K", "lima": "L", "mike": "M", "november": "N", "oscar": "O", "papa": "P",
    "quebec": "Q", "romeo": "R", "sierra": "S", "tango": "T", "uniform": "U", "victor": "V",
    "whiskey": "W", "whisky": "W", "x-ray": "X", "xray": "X", "yankee": "Y", "zulu": "Z",
}
PHONETIC = {v: k.capitalize() for k, v in reversed(list(NATO.items()))}

_TOKEN = re.compile(r"x-ray|[A-Za-z]+|\d+|[.!?;:]")
_NUMBER_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6}


def spelled_runs(text: str) -> list[list[str | None]]:
    """Every run of spoken letters in ``text``; ``None`` stands for a blank square.

    "1 Across is now B, O, O, T." -> [['B', 'O', 'O', 'T']]
    "4 letters: S, blank, E, 2 blanks" -> [['S', None, 'E', None, None]]
    A capitalised word of two or more letters ("BOOT") is also a run.
    """
    tokens = _TOKEN.findall(text)
    runs: list[list[str | None]] = []
    run: list[str | None] = []
    letters_in_run = 0

    def close() -> None:
        nonlocal run, letters_in_run
        if letters_in_run >= 1 and len(run) >= 2:
            runs.append(run)
        run, letters_in_run = [], 0

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        low = tok.lower()
        nxt = tokens[i + 1].lower() if i + 1 < len(tokens) else ""
        if len(tok) == 1 and tok.isalpha() and tok.isupper():
            run.append(tok)
            letters_in_run += 1
            if nxt == "as" and i + 3 < len(tokens) and tokens[i + 2].lower() == "in":
                i += 3  # "B as in boy"
        elif low in NATO:
            run.append(NATO[low])
            letters_in_run += 1
        elif low == "blank":
            run.append(None)
        elif (tok.isdigit() or low in _NUMBER_WORDS) and nxt == "blanks":
            run.extend([None] * (int(tok) if tok.isdigit() else _NUMBER_WORDS[low]))
            i += 1
        elif tok.isalpha() and tok.isupper() and len(tok) >= 2:
            close()
            runs.append(list(tok))
        else:
            close()
        i += 1
    close()
    return runs


def spelled_words(text: str) -> set[str]:
    """Complete words spelled out or written in capitals in ``text``."""
    return {"".join(r) for r in spelled_runs(text) if all(r) and len(r) >= 2}  # type: ignore[arg-type]


def plain_words(text: str) -> set[str]:
    return {w.upper() for w in re.findall(r"[A-Za-z]+", text)}


def phonetic(word: str) -> str:
    return ", ".join(f"{ch} as in {PHONETIC.get(ch, ch)}" for ch in word)
