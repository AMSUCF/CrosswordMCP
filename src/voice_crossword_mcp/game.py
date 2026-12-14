"""The game itself: what's filled in, where the player is, and how each move is spoken.

Every public method returns a dict with a ``say`` string written for the ear, plus a
few plain fields the voice agent can reason with. The solution never appears in a
result unless the player asked to reveal it.
"""

from __future__ import annotations

import re
import time
from typing import Any

from . import speech
from .policy import Policy
from .puzzle import STANDARD_GROUPS, Clue, Coord, Puzzle

STEPS = ("stay", "next", "previous", "next_unfilled", "previous_unfilled")
STATUSES = ("unfilled", "partial", "blank", "filled", "all")
MAX_CELL_CHARS = 10


class GameError(Exception):
    """Something the player (or agent) should hear and can fix. The message is speakable."""


def _key(coord: Coord) -> str:
    return f"{coord[0]},{coord[1]}"


class Game:
    def __init__(self, puzzle: Puzzle, source: str, state: dict[str, Any] | None = None,
                 policy: Policy | None = None) -> None:
        self.puzzle = puzzle
        self.source = source
        self.policy = policy or Policy()
        state = state or {}
        self.fill: dict[Coord, str] = {}
        for key, value in (state.get("fill") or {}).items():
            x, _, y = key.partition(",")
            coord = (int(x), int(y))
            if coord in puzzle.cells and isinstance(value, str) and value:
                self.fill[coord] = value
        if not state:
            for coord, cell in puzzle.cells.items():
                if cell.given:
                    self.fill[coord] = cell.given
        self.revealed: set[Coord] = set()
        for key in state.get("revealed") or []:
            x, _, y = key.partition(",")
            self.revealed.add((int(x), int(y)))
        current = state.get("current")
        self.current: str = current if current in puzzle._by_id else puzzle.clues[0].id
        self.auto_check: bool = bool(state.get("auto_check", False))
        self.phonetic: bool = bool(state.get("phonetic", False))
        self.checks: int = int(state.get("checks", 0))
        self.started: float = float(state.get("started") or time.time())
        self.completed: float | None = state.get("completed")
        marked = sum(1 for c in puzzle.cells.values() if c.shaded or c.circled)
        # Shading that covers most of the grid is decoration (grid art), not a hint.
        self._marks_matter = 0 < marked <= 0.6 * len(puzzle.cells)

    # ------------------------------------------------------------------ persistence

    def to_state(self) -> dict[str, Any]:
        return {
            "puzzle_id": self.puzzle.id, "title": self.puzzle.title, "source": self.source,
            "fill": {_key(c): v for c, v in sorted(self.fill.items())},
            "revealed": sorted(_key(c) for c in self.revealed),
            "current": self.current, "auto_check": self.auto_check, "phonetic": self.phonetic,
            "checks": self.checks, "started": self.started, "completed": self.completed,
            "updated": time.time(),
            "progress": {"filled": len(self.fill), "squares": len(self.puzzle.cells)},
        }

    # ---------------------------------------------------------------------- lookups

    def _letters(self, clue: Clue) -> list[str | None]:
        return [self.fill.get(c) for c in clue.cells]

    def _is_right(self, coord: Coord) -> bool:
        sol = self.puzzle.cells[coord].solution
        got = self.fill.get(coord)
        if not sol or not got:
            return False
        return got == sol or (len(sol) > 1 and got == sol[0])  # rebus: first letter counts

    def _status(self, clue: Clue) -> str:
        filled = sum(1 for ch in self._letters(clue) if ch)
        return "blank" if filled == 0 else "filled" if filled == len(clue.cells) else "partial"

    def find_clue(self, ref: str | None) -> Clue:
        """Resolve what a player said ('17 across', '17A', 'rows b', '5') to a clue."""
        puzzle = self.puzzle
        if ref is None or not ref.strip():
            return puzzle.clue(self.current)
        raw = ref.strip().lower()
        if raw in puzzle._by_id:
            return puzzle.clue(raw)
        text = re.sub(r"[^a-z0-9]+", " ", raw).strip()
        text = re.sub(r"^(clue|number|no)\s+", "", text)

        def pick(group: str, label: str) -> Clue | None:
            for clue in puzzle.clues:
                if clue.group.lower() == group and clue.label.lower() == label:
                    return clue
            return None

        groups = [g.lower() for g in puzzle.groups]
        aliases: dict[str, str] = {}
        for g in groups:
            aliases[re.sub(r"[^a-z0-9]+", " ", g).strip()] = g
            if g.endswith("s"):
                aliases[re.sub(r"[^a-z0-9]+", " ", g[:-1]).strip()] = g  # "row a" for "Rows"
        short = re.fullmatch(r"(\w+?)\s*([ad])", text)
        if short and all(g in groups for g in STANDARD_GROUPS):
            found = pick("across" if short.group(2) == "a" else "down", short.group(1))
            if found:
                return found
        for alias, group in sorted(aliases.items(), key=lambda kv: -len(kv[0])):
            for pat in (rf"{re.escape(alias)}\s+(\w+)", rf"(\w+)\s+{re.escape(alias)}"):
                m = re.fullmatch(pat, text)
                if m and (found := pick(group, m.group(1))):
                    return found
        matches = [c for c in puzzle.clues if c.label.lower() == text]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            names = speech.join([c.name for c in matches]).replace(" and ", " or ")
            raise GameError(f"There is more than one clue with that number: {names}. Which one?")
        example = puzzle.clues[0].name
        raise GameError(f"I couldn't find a clue called {ref.strip()!r}. "
                        f"Clues in this puzzle are named like {example}.")

    def _stepped(self, clue: Clue, step: str) -> Clue:
        clues = self.puzzle.clues
        i = clues.index(clue)
        if step == "stay":
            return clue
        direction = -1 if step.startswith("previous") else 1
        for hop in range(1, len(clues) + 1):
            cand = clues[(i + direction * hop) % len(clues)]
            if not step.endswith("unfilled") or self._status(cand) != "filled":
                return cand
        raise GameError("Every clue is filled in already.")

    # ----------------------------------------------------------------- descriptions

    def _marks(self, clue: Clue) -> str:
        if not self._marks_matter:
            return ""
        out = []
        for attr, word in (("circled", "circled"), ("shaded", "shaded")):
            nums = [i for i, c in enumerate(clue.cells, 1) if getattr(self.puzzle.cells[c], attr)]
            if not nums:
                continue
            if len(nums) == len(clue.cells):
                out.append(f"Every square of this entry is {word}.")
            else:
                verb = "is" if len(nums) == 1 else "are"
                out.append(f"{speech.positions(nums).capitalize()} {verb} {word}.")
        return " ".join(out)

    def _clue_text(self, clue: Clue) -> str:
        text = speech.clue_text(clue.text)
        if clue.enumeration and clue.enumeration not in text:
            text = f"{text} ({clue.enumeration})"
        return text

    def describe(self, clue: Clue, brief: bool = False) -> dict[str, Any]:
        letters = self._letters(clue)
        text = self._clue_text(clue)
        say = f"{clue.name}. {speech.sentence(text)} {speech.entry_state(letters, self.phonetic)}"
        marks = "" if brief else self._marks(clue)
        info: dict[str, Any] = {
            "clue": clue.name, "text": text, "length": len(clue.cells),
            "pattern": speech.compact(letters), "status": self._status(clue),
        }
        if all(letters):
            info["entry"] = "".join(ch or "" for ch in letters)
        info["say"] = f"{say} {marks}".strip()
        return info

    def _progress(self) -> dict[str, int]:
        done = sum(1 for c in self.puzzle.clues if self._status(c) == "filled")
        return {"squares_filled": len(self.fill), "squares": len(self.puzzle.cells),
                "clues_filled": done, "clues": len(self.puzzle.clues)}

    def _progress_sentence(self) -> str:
        p = self._progress()
        return (f"{p['squares_filled']} of {p['squares']} squares filled, "
                f"{p['clues_filled']} of {p['clues']} clues complete.")

    def _completion(self) -> str:
        """A closing sentence once every square has a letter; empty until then."""
        if len(self.fill) < len(self.puzzle.cells):
            return ""
        if not self.puzzle.has_solution:
            return "The grid is full. This puzzle has no built-in solution to check against."
        wrong = sum(1 for c in self.puzzle.cells if not self._is_right(c))
        if wrong:
            return (f"The grid is full, but {speech.plural(wrong, 'square')} "
                    f"{'is' if wrong == 1 else 'are'} wrong.")
        if not self.completed:
            self.completed = time.time()
        if self.revealed:
            return (f"The puzzle is complete and correct, with "
                    f"{speech.plural(len(self.revealed), 'square')} revealed along the way.")
        return "That completes the puzzle, and every square is correct. Congratulations!"

    # ------------------------------------------------------------------ reading

    def intro(self, resumed: bool) -> dict[str, Any]:
        p = self.puzzle
        counts = speech.join([f"{sum(1 for c in p.clues if c.group == g)} {g}" for g in p.groups])
        by = f" by {p.author}" if p.author else ""
        parts = [f"{'Resuming' if resumed else 'Opened'} {p.title}{by}.",
                 f"The grid is {p.width} wide by {p.height} tall, with {len(p.clues)} clues: {counts}."]
        if not p.is_standard:
            parts.append("This is a variety puzzle, so listen to the instructions.")
        if p.notes:
            parts.append(f"Constructor's note: {speech.sentence(p.notes)}")
        if p.copyright:
            parts.append(speech.sentence(p.copyright))
        if resumed:
            parts.append(self._progress_sentence())
        current = self.describe(self.puzzle.clue(self.current))
        parts.append(("You were on " if resumed else "First clue: ") + current["say"])
        return {"ok": True, "puzzle_id": p.id, "title": p.title, "author": p.author,
                "copyright": p.copyright, "notes": p.notes, "standard_crossword": p.is_standard,
                "can_check_answers": p.has_solution, "progress": self._progress(),
                "current_clue": current["clue"], "say": " ".join(parts)}

    def read_clue(self, ref: str | None = None, step: str = "stay") -> dict[str, Any]:
        clue = self._stepped(self.find_clue(ref), step)
        self.current = clue.id
        return {"ok": True, **self.describe(clue)}

    def list_clues(self, status: str = "unfilled", group: str | None = None,
                   sort: str = "puzzle_order", limit: int = 5, offset: int = 0) -> dict[str, Any]:
        clues = self.puzzle.clues
        if group:
            wanted = group.strip().lower()
            names = {g.lower(): g for g in self.puzzle.groups}
            if wanted not in names:
                raise GameError(f"There is no clue list called {group!r}. "
                                f"This puzzle has {speech.join(self.puzzle.groups)}.")
            clues = [c for c in clues if c.group == names[wanted]]
        wanted_states = {"unfilled": ("blank", "partial"), "all": ("blank", "partial", "filled")
                         }.get(status, (status,))
        matching = [c for c in clues if self._status(c) in wanted_states]
        if sort == "most_filled":
            def ratio(c: Clue) -> float:
                return sum(1 for ch in self._letters(c) if ch) / len(c.cells)
            matching.sort(key=ratio, reverse=True)
        page = matching[offset:offset + limit]
        items = [self.describe(c, brief=True) for c in page]
        label = {"unfilled": "unfinished", "partial": "partly filled", "blank": "blank",
                 "filled": "filled-in", "all": ""}[status]
        scope = f" in {page[0].group}" if group and page else ""
        if not matching:
            say = f"There are no {label} clues{scope}.".replace("  ", " ")
        else:
            head = f"{speech.plural(len(matching), (label + ' clue').strip())}{scope}."
            if len(matching) > len(page):
                head += (f" Here {'is' if len(page) == 1 else 'are'} the first {len(page)}." if offset == 0
                         else f" Here {'is' if len(page) == 1 else 'are'} {len(page)} more.")
            say = " ".join([head] + [i["say"] for i in items])
        more = offset + len(page) < len(matching)
        return {"ok": True, "total": len(matching), "count": len(page), "offset": offset,
                "has_more": more, "next_offset": offset + len(page) if more else None,
                "clues": [{k: v for k, v in i.items() if k != "say"} for i in items], "say": say}

    def crossings(self, ref: str | None = None, position: int | None = None,
                  only_blank: bool = True) -> dict[str, Any]:
        clue = self.find_clue(ref)
        self.current = clue.id
        n = len(clue.cells)
        if position is not None and not 1 <= position <= n:
            raise GameError(f"{clue.name} has {speech.plural(n, 'letter')}, so there is no letter {position}.")
        wanted = [position] if position else [
            i for i in range(1, n + 1) if not only_blank or not self.fill.get(clue.cells[i - 1])]
        if not wanted:
            return {"ok": True, "clue": clue.name, "crossings": [],
                    "say": f"{clue.name} is completely filled in. Ask for a particular letter's "
                           "crossing, or for all crossings, if you want them."}
        out, lines = [], []
        for pos in wanted:
            coord = clue.cells[pos - 1]
            here = self.fill.get(coord)
            mine = f"Letter {pos}" + (f", {speech.letter(here, self.phonetic)}," if here else "")
            others = [(self.puzzle.clue(cid), p) for cid, p in self.puzzle.clues_at(coord)
                      if cid != clue.id]
            if not others:
                lines.append(f"{mine} has no crossing entry.")
                out.append({"position": pos, "letter": here, "crossing": None})
                continue
            for other, other_pos in others:
                info = self.describe(other, brief=True)
                lines.append(f"{mine} is letter {other_pos + 1} of {info['say']}")
                out.append({"position": pos, "letter": here, "crossing": info["clue"],
                            "crossing_position": other_pos + 1, "crossing_text": info["text"],
                            "crossing_pattern": info["pattern"]})
        me = self.describe(clue, brief=True)
        return {"ok": True, "clue": clue.name, "pattern": me["pattern"], "crossings": out,
                "say": " ".join(lines)}

    def describe_grid(self, row: int | None = None) -> dict[str, Any]:
        p = self.puzzle
        if row is None:
            voids = p.width * p.height - len(p.cells) - len(p.blocks)
            bits = [f"The grid is {p.width} squares wide and {p.height} tall.",
                    f"It has {speech.plural(len(p.cells), 'letter square')}"
                    + (f" and {speech.plural(len(p.blocks), 'black square')}" if p.blocks else "")
                    + (f", plus {speech.plural(voids, 'gap')} where there is no square" if voids else "")
                    + "."]
            if self._marks_matter:
                for attr in ("circled", "shaded"):
                    k = sum(1 for c in p.cells.values() if getattr(c, attr))
                    if k:
                        bits.append(f"{speech.plural(k, 'square')} {'is' if k == 1 else 'are'} {attr}.")
            sizes = [len(c.cells) for c in p.clues]
            longest = [c.name for c in p.clues if len(c.cells) == max(sizes)]
            bits.append(f"The longest {'entry is' if len(longest) == 1 else 'entries are'} "
                        f"{speech.join(longest[:4])}, at {max(sizes)} letters.")
            bits.append("Ask for a row by number to hear it square by square.")
            return {"ok": True, "width": p.width, "height": p.height, "say": " ".join(bits)}
        if not 1 <= row <= p.height:
            raise GameError(f"The grid has {p.height} rows, so there is no row {row}.")
        parts: list[str] = []
        x = 1
        while x <= p.width:
            coord = (x, row)
            if coord in p.cells:
                run = []
                while (x, row) in p.cells:
                    run.append((x, row))
                    x += 1
                across = next((p.clue(cid) for cid, pos in p.clues_at(run[0])
                               if pos == 0 and p.clue(cid).cells[:len(run)] == run), None)
                letters = speech.pattern([self.fill.get(c) for c in run], self.phonetic)
                lead = f"{across.name}, " if across else ""
                parts.append(f"{lead}{speech.plural(len(run), 'square')}: {letters}")
            else:
                kind = "black square" if coord in p.blocks else "gap"
                n = 0
                while x <= p.width and (x, row) not in p.cells and (
                        ((x, row) in p.blocks) == (kind == "black square")):
                    n += 1
                    x += 1
                parts.append(kind if n == 1 else speech.plural(n, kind))
        return {"ok": True, "row": row, "say": f"Row {row}, left to right: " + "; ".join(parts) + "."}

    def status(self) -> dict[str, Any]:
        p = self.puzzle
        current = p.clue(self.current)
        by = f" by {p.author}" if p.author else ""
        modes = []
        if self.auto_check:
            modes.append("Answers are checked as you enter them.")
        if self.phonetic:
            modes.append("Letters are spelled with the phonetic alphabet.")
        say = " ".join([f"{p.title}{by}.", self._progress_sentence(),
                        f"You are on {current.name}.", *modes, self._completion()]).strip()
        return {"ok": True, "puzzle_id": p.id, "title": p.title, "author": p.author,
                "copyright": p.copyright, "notes": p.notes, "progress": self._progress(),
                "current_clue": current.name, "auto_check": self.auto_check,
                "overwrite_policy": self.policy.overwrite, "reveal_policy": self.policy.reveals,
                "phonetic_spelling": self.phonetic, "squares_revealed": len(self.revealed),
                "times_checked": self.checks, "say": say}

    # ------------------------------------------------------------------ writing

    def _wrong_positions(self, clue: Clue) -> list[int]:
        return [i for i, c in enumerate(clue.cells, 1) if self.fill.get(c) and not self._is_right(c)]

    def _after_write(self, clue: Clue) -> str:
        """Auto-check verdict (if on) and completion news, after squares changed."""
        bits = []
        if self.auto_check and self.puzzle.has_solution:
            wrong = self._wrong_positions(clue)
            if wrong:
                verb = "doesn't" if len(wrong) == 1 else "don't"
                bits.append(f"{speech.positions(wrong).capitalize()} {verb} match the solution.")
            elif all(self._letters(clue)):
                bits.append("That's correct.")
        bits.append(self._completion())
        return " ".join(b for b in bits if b)

    def _put(self, clue: Clue, pos: int, value: str) -> str | None:
        """Write one square; return a spoken note if that altered a crossing entry."""
        coord = clue.cells[pos]
        old = self.fill.get(coord)
        self.fill[coord] = value
        self.revealed.discard(coord)
        if old and old != value:
            for cid, other_pos in self.puzzle.clues_at(coord):
                if cid != clue.id:
                    return (f"letter {other_pos + 1} of {self.puzzle.clue(cid).name} from "
                            f"{speech.letter(old, self.phonetic)} to {speech.letter(value, self.phonetic)}")
        return None

    def _conflicts(self, clue: Clue, values: dict[int, str]) -> list[str]:
        """Crossing letters that writing ``values`` (0-based position -> letter) would change."""
        notes = []
        for pos, value in values.items():
            coord = clue.cells[pos]
            old = self.fill.get(coord)
            if old and old != value:
                for cid, other_pos in self.puzzle.clues_at(coord):
                    if cid != clue.id:
                        notes.append(f"letter {other_pos + 1} of {self.puzzle.clue(cid).name} from "
                                     f"{speech.letter(old, self.phonetic)} to {speech.letter(value, self.phonetic)}")
        return notes

    def _ask_first(self, clue: Clue, values: dict[int, str], what: str, overwrite: bool) -> dict[str, Any] | None:
        """Under the 'ask' overwrite policy, refuse (and ask) before changing crossing letters."""
        if self.policy.overwrite != "ask" or overwrite:
            return None
        notes = self._conflicts(clue, values)
        if not notes:
            return None
        self.current = clue.id
        return {"ok": False, "needs_confirmation": True, "clue": clue.name, "conflicts": notes,
                "say": f"{what} would change {speech.join(notes)}. Nothing was entered yet. "
                       "Should I change "
                       f"{'it' if len(notes) == 1 else 'them'}?"}

    def enter_answer(self, answer: str, ref: str | None = None, overwrite: bool = False) -> dict[str, Any]:
        clue = self.find_clue(ref)
        chars = [ch for ch in answer.upper() if ch.isalnum()]
        n = len(clue.cells)
        if not chars:
            raise GameError("I didn't get any letters to enter.")
        if len(chars) == n:
            values = chars
        else:
            sols = [self.puzzle.cells[c].solution or "" for c in clue.cells]
            if any(len(s) > 1 for s in sols) and sum(len(s) for s in sols) == len(chars):
                values, i = [], 0  # squares holding several letters each (a rebus entry)
                for s in sols:
                    values.append("".join(chars[i:i + len(s)]))
                    i += len(s)
            else:
                raise GameError(f"{''.join(chars)} has {speech.plural(len(chars), 'letter')}, but "
                                f"{clue.name} has {speech.plural(n, 'square')}. Nothing was entered.")
        asked = self._ask_first(clue, dict(enumerate(values)),
                                f"Entering {''.join(values)} in {clue.name}", overwrite)
        if asked:
            return asked
        changes = [note for i, v in enumerate(values) if (note := self._put(clue, i, v))]
        self.current = clue.id
        say = f"{clue.name} is now {speech.spell(values, self.phonetic)}."
        if changes:
            say += f" That changed {speech.join(changes)}."
        return {"ok": True, "clue": clue.name, "entry": "".join(values),
                "changed_crossings": len(changes), "progress": self._progress(),
                "say": f"{say} {self._after_write(clue)}".strip()}

    def set_letter(self, position: int, letter: str, ref: str | None = None,
                   overwrite: bool = False) -> dict[str, Any]:
        clue = self.find_clue(ref)
        n = len(clue.cells)
        if not 1 <= position <= n:
            raise GameError(f"{clue.name} has {speech.plural(n, 'letter')}, so there is no letter {position}.")
        value = "".join(ch for ch in letter.upper() if ch.isalnum())
        if not value or len(value) > MAX_CELL_CHARS:
            raise GameError("Give me a single letter for that square. To clear it, erase it instead.")
        asked = self._ask_first(clue, {position - 1: value},
                                f"Putting {speech.letter(value, self.phonetic)} in letter {position} of {clue.name}",
                                overwrite)
        if asked:
            return asked
        note = self._put(clue, position - 1, value)
        self.current = clue.id
        say = (f"Letter {position} of {clue.name} is now {speech.letter(value, self.phonetic)}. "
               f"{speech.entry_state(self._letters(clue), self.phonetic)}")
        if note:
            say += f" That changed {note}."
        return {"ok": True, "clue": clue.name, "pattern": speech.compact(self._letters(clue)),
                "progress": self._progress(), "say": f"{say} {self._after_write(clue)}".strip()}

    def erase(self, ref: str | None = None, position: int | None = None,
              keep_crossing_letters: bool = True) -> dict[str, Any]:
        clue = self.find_clue(ref)
        n = len(clue.cells)
        self.current = clue.id
        if position is not None:
            if not 1 <= position <= n:
                raise GameError(f"{clue.name} has {speech.plural(n, 'letter')}, so there is no letter {position}.")
            gone = self.fill.pop(clue.cells[position - 1], None)
            self.revealed.discard(clue.cells[position - 1])
            say = (f"Erased letter {position} of {clue.name}." if gone
                   else f"Letter {position} of {clue.name} was already blank.")
            return {"ok": True, "clue": clue.name, "erased": 1 if gone else 0,
                    "pattern": speech.compact(self._letters(clue)),
                    "say": f"{say} {speech.entry_state(self._letters(clue), self.phonetic)}"}
        erased, kept = 0, []
        for i, coord in enumerate(clue.cells, 1):
            if coord not in self.fill:
                continue
            locked = keep_crossing_letters and any(
                cid != clue.id and self._status(self.puzzle.clue(cid)) == "filled"
                for cid, _ in self.puzzle.clues_at(coord))
            if locked:
                kept.append(i)
            else:
                del self.fill[coord]
                self.revealed.discard(coord)
                erased += 1
        if not erased and not kept:
            say = f"{clue.name} was already blank."
        else:
            say = f"Erased {speech.plural(erased, 'letter')} from {clue.name}."
            if kept:
                say += (f" Kept {speech.positions(kept)}, because "
                        f"{'it belongs' if len(kept) == 1 else 'they belong'} to finished crossing entries.")
            say += f" {speech.entry_state(self._letters(clue), self.phonetic)}"
        return {"ok": True, "clue": clue.name, "erased": erased, "kept_positions": kept,
                "pattern": speech.compact(self._letters(clue)), "say": say}

    def check(self, scope: str = "clue", ref: str | None = None,
              erase_wrong: bool = False) -> dict[str, Any]:
        if not self.puzzle.has_solution:
            raise GameError("This puzzle file doesn't include its solution, so I can't check answers.")
        self.checks += 1
        if scope == "clue":
            clue = self.find_clue(ref)
            self.current = clue.id
            wrong = self._wrong_positions(clue)
            blanks = sum(1 for ch in self._letters(clue) if not ch)
            if wrong:
                say = (f"In {clue.name}, {speech.positions(wrong)} "
                       f"{'is' if len(wrong) == 1 else 'are'} wrong.")
            elif blanks == len(clue.cells):
                say = f"Nothing is entered in {clue.name} yet."
            elif blanks:
                say = f"Everything entered so far in {clue.name} is correct."
            else:
                say = f"{clue.name} is correct."
            if blanks and blanks != len(clue.cells):
                say += f" {speech.plural(blanks, 'square')} still blank."
            if erase_wrong and wrong:
                for pos in wrong:
                    self.fill.pop(clue.cells[pos - 1], None)
                say += " I erased the wrong ones."
            return {"ok": True, "clue": clue.name, "wrong_positions": wrong, "blank_squares": blanks,
                    "correct": not wrong and not blanks, "say": say}
        wrong_cells = [c for c in self.puzzle.cells if self.fill.get(c) and not self._is_right(c)]
        blanks = len(self.puzzle.cells) - len(self.fill)
        by_clue: dict[str, list[int]] = {}
        for coord in wrong_cells:
            cid, pos = self.puzzle.clues_at(coord)[0]
            by_clue.setdefault(cid, []).append(pos + 1)
        if not wrong_cells:
            say = ("Every square is correct. The puzzle is solved!" if not blanks else
                   f"No mistakes so far. {speech.plural(blanks, 'square')} still blank.")
        else:
            where = [f"{speech.positions(sorted(ps))} of {self.puzzle.clue(cid).name}"
                     for cid, ps in list(by_clue.items())[:6]]
            say = (f"{speech.plural(len(wrong_cells), 'square')} "
                   f"{'is' if len(wrong_cells) == 1 else 'are'} wrong: {speech.join(where)}"
                   + (", and more." if len(by_clue) > 6 else "."))
            if blanks:
                say += f" {speech.plural(blanks, 'square')} still blank."
            if erase_wrong:
                for coord in wrong_cells:
                    del self.fill[coord]
                say += " I erased the wrong ones."
        return {"ok": True, "wrong_squares": len(wrong_cells), "blank_squares": blanks,
                "entries_with_mistakes": [self.puzzle.clue(cid).name for cid in by_clue],
                "correct": not wrong_cells and not blanks, "say": say}

    def reveal(self, scope: str = "letter", ref: str | None = None,
               position: int | None = None, confirm: bool = False) -> dict[str, Any]:
        if not self.puzzle.has_solution:
            raise GameError("This puzzle file doesn't include its solution, so there is nothing to reveal.")
        if scope != "letter" and self.policy.reveals == "letters":
            raise GameError("I can only reveal one letter at a time. Ask for a letter, or hear the "
                            "crossing clues instead.")
        if scope != "letter" and self.policy.reveals == "confirm" and not confirm:
            what = ("the whole solution" if scope == "puzzle"
                    else f"the whole answer to {self.find_clue(ref).name}")
            return {"ok": False, "needs_confirmation": True, "scope": scope,
                    "say": f"That would give away {what}. Nothing is revealed yet. "
                           "Do you want me to reveal it?"}
        cells = self.puzzle.cells
        if scope == "puzzle":
            for coord, cell in cells.items():
                if not self._is_right(coord):
                    self.fill[coord] = cell.solution or ""
                    self.revealed.add(coord)
            return {"ok": True, "progress": self._progress(),
                    "say": "I filled in the whole solution. Ask for any clue to hear its answer."}
        clue = self.find_clue(ref)
        self.current = clue.id
        n = len(clue.cells)
        if scope == "letter":
            if position is None:  # default to the first square that still needs help
                position = next((i for i, c in enumerate(clue.cells, 1) if not self._is_right(c)), None)
                if position is None:
                    return {"ok": True, "clue": clue.name,
                            "say": f"{clue.name} is already completely correct."}
            if not 1 <= position <= n:
                raise GameError(f"{clue.name} has {speech.plural(n, 'letter')}, so there is no letter {position}.")
            targets = [position]
        else:
            targets = list(range(1, n + 1))
        for pos in targets:
            coord = clue.cells[pos - 1]
            if not self._is_right(coord):
                self.fill[coord] = cells[coord].solution or ""
                self.revealed.add(coord)
        letters = self._letters(clue)
        if scope == "letter":
            got = letters[targets[0] - 1] or ""
            say = (f"Letter {targets[0]} of {clue.name} is {speech.letter(got, self.phonetic)}. "
                   f"{speech.entry_state(letters, self.phonetic)}")
        else:
            word = "".join(ch or "" for ch in letters)
            say = f"{clue.name} is {word}, spelled {speech.spell([ch or '' for ch in letters], self.phonetic)}."
        result: dict[str, Any] = {"ok": True, "clue": clue.name, "pattern": speech.compact(letters),
                                  "progress": self._progress()}
        if scope == "clue":
            result["entry"] = "".join(ch or "" for ch in letters)
        done = self._completion()
        if done.startswith("The grid is full"):
            done = ""  # a full-but-wrong grid is not news worth repeating after a reveal
        result["say"] = f"{say} {done}".strip()
        return result

    def set_options(self, auto_check: bool | None = None,
                    phonetic_spelling: bool | None = None) -> dict[str, Any]:
        said = []
        if auto_check is not None:
            self.auto_check = auto_check
            said.append("I'll tell you right away whether each answer is correct." if auto_check
                        else "I'll only check answers when you ask.")
        if phonetic_spelling is not None:
            self.phonetic = phonetic_spelling
            said.append("I'll spell letters with the phonetic alphabet, like Alfa, Bravo, Charlie."
                        if phonetic_spelling else "I'll spell with plain letter names.")
        if not said:
            said.append(f"Check-as-you-go is {'on' if self.auto_check else 'off'}, and phonetic "
                        f"spelling is {'on' if self.phonetic else 'off'}.")
        return {"ok": True, "auto_check": self.auto_check, "phonetic_spelling": self.phonetic,
                "say": " ".join(said)}
