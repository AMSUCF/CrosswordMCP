"""Turning grid state into sentences that sound right when read aloud.

Nothing here draws a grid. A solver who can't see the screen needs letter
patterns, positions and counts in words, short enough to hold in the ear.
"""

from __future__ import annotations

import re

NATO = {
    "A": "Alfa", "B": "Bravo", "C": "Charlie", "D": "Delta", "E": "Echo", "F": "Foxtrot",
    "G": "Golf", "H": "Hotel", "I": "India", "J": "Juliett", "K": "Kilo", "L": "Lima",
    "M": "Mike", "N": "November", "O": "Oscar", "P": "Papa", "Q": "Quebec", "R": "Romeo",
    "S": "Sierra", "T": "Tango", "U": "Uniform", "V": "Victor", "W": "Whiskey",
    "X": "X-ray", "Y": "Yankee", "Z": "Zulu",
}

_BLANKS = re.compile(r"_{2,}")


def plural(n: int, word: str, plural_form: str | None = None) -> str:
    return f"{n} {word if n == 1 else (plural_form or word + 's')}"


def join(items: list[str]) -> str:
    """'a', 'a and b', 'a, b and c'."""
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def letter(ch: str, phonetic: bool = False) -> str:
    """One square's content, spoken. A square can hold several letters (a rebus)."""
    if phonetic:
        return " ".join(NATO.get(c, c) for c in ch)
    return ch


def spell(letters: list[str], phonetic: bool = False) -> str:
    """'S, P, A, M' or 'Sierra, Papa, Alfa, Mike'."""
    return ", ".join(letter(ch, phonetic) for ch in letters)


def pattern(letters: list[str | None], phonetic: bool = False) -> str:
    """Describe an entry's squares in order, folding runs of empty squares together.

    [None, None, 'A', None] -> '2 blanks, A, blank'
    """
    parts: list[str] = []
    run = 0
    for ch in letters:
        if ch:
            if run:
                parts.append("blank" if run == 1 else f"{run} blanks")
                run = 0
            parts.append(letter(ch, phonetic))
        else:
            run += 1
    if run:
        parts.append("blank" if run == 1 else f"{run} blanks")
    return ", ".join(parts)


def entry_state(letters: list[str | None], phonetic: bool = False) -> str:
    """A full sentence about an entry: its length and what is filled in."""
    n = len(letters)
    filled = sum(1 for ch in letters if ch)
    size = plural(n, "letter")
    if filled == 0:
        return f"{size}, all blank." if n > 1 else "1 letter, blank."
    if filled == n:
        return f"{size}, filled in: {spell([ch or '' for ch in letters], phonetic)}."
    return f"{size}: {pattern(letters, phonetic)}."


def compact(letters: list[str | None]) -> str:
    """Machine-friendly pattern such as '_A__E' (rebus squares in brackets)."""
    return "".join("_" if not ch else (ch if len(ch) == 1 else f"[{ch}]") for ch in letters)


def clue_text(text: str) -> str:
    """Make clue text speakable: a fill-in-the-blank '___' becomes the word 'blank'."""
    return _BLANKS.sub("blank", text).strip()


def sentence(text: str) -> str:
    """Ensure the text ends like a sentence so the next one doesn't run into it."""
    text = text.strip()
    if not text:
        return text
    return text if text.rstrip("\"'”’)")[-1:] in ".?!…:" else text + "."


def positions(nums: list[int]) -> str:
    """'letter 2', 'letters 2 and 4'."""
    word = "letter" if len(nums) == 1 else "letters"
    return f"{word} {join([str(n) for n in nums])}"
