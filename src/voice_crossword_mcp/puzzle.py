"""Puzzle model and parsers for the two formats Crossword Nexus publishes: ipuz and JPZ.

Everything is normalised to one shape: a set of cells and an ordered list of clues,
where each clue owns an ordered list of cells. That covers ordinary Across/Down
crosswords and also variety puzzles whose entries bend or overlap (Two-Tone,
Patchwork, spirals), as long as the file says which squares each clue uses.
"""

from __future__ import annotations

import html
import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from xml.etree import ElementTree

Coord = tuple[int, int]  # (column, row), both starting at 1

STANDARD_GROUPS = ("across", "down")
WHITE = {"ffffff", "fff", "white", ""}


class UnsupportedPuzzle(Exception):
    """The file is readable but cannot be played by voice. The message is speakable."""


@dataclass
class Cell:
    x: int
    y: int
    solution: str | None = None
    number: str | None = None
    circled: bool = False
    shaded: bool = False
    given: str | None = None  # a letter the constructor pre-filled


@dataclass
class Clue:
    id: str  # stable key, e.g. "across:17"
    group: str  # display name of its clue list, e.g. "Across", "Rows"
    label: str  # the clue's number or letter, e.g. "17", "A"
    text: str
    cells: list[Coord]
    enumeration: str | None = None

    @property
    def name(self) -> str:
        """How the clue is spoken: '17 Across', or 'Rows A' in a variety puzzle."""
        if self.group.lower() in STANDARD_GROUPS:
            return f"{self.label} {self.group}"
        return f"{self.group} {self.label}"


@dataclass
class Puzzle:
    id: str
    title: str
    author: str
    copyright: str
    notes: str
    width: int
    height: int
    cells: dict[Coord, Cell]
    blocks: set[Coord]
    clues: list[Clue]
    fmt: str
    _by_id: dict[str, Clue] = field(default_factory=dict, repr=False)
    _crossers: dict[Coord, list[tuple[str, int]]] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        self._by_id = {c.id: c for c in self.clues}
        for clue in self.clues:
            for pos, coord in enumerate(clue.cells):
                self._crossers.setdefault(coord, []).append((clue.id, pos))

    @property
    def groups(self) -> list[str]:
        seen: list[str] = []
        for clue in self.clues:
            if clue.group not in seen:
                seen.append(clue.group)
        return seen

    @property
    def is_standard(self) -> bool:
        return all(g.lower() in STANDARD_GROUPS for g in self.groups)

    @property
    def has_solution(self) -> bool:
        return all(c.solution for c in self.cells.values())

    def clue(self, clue_id: str) -> Clue:
        return self._by_id[clue_id]

    def clues_at(self, coord: Coord) -> list[tuple[str, int]]:
        """Every (clue id, position within that clue) that uses this square."""
        return self._crossers.get(coord, [])


# --------------------------------------------------------------------------- helpers

_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")


def clean_text(value: object) -> str:
    """Strip HTML markup and tidy whitespace from clue and metadata text."""
    if value is None:
        return ""
    text = html.unescape(_TAG.sub("", str(value)))
    return _SPACE.sub(" ", text).strip()


def slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "puzzle"


def _is_shaded(color: object) -> bool:
    return isinstance(color, str) and color.lstrip("#").lower() not in WHITE


def _finish(puzzle_id: str, meta: dict[str, str], width: int, height: int,
            cells: dict[Coord, Cell], blocks: set[Coord],
            raw_groups: list[tuple[str, list[tuple[str, str, list[Coord], str | None]]]],
            fmt: str) -> Puzzle:
    """Shared tail of both parsers: label the clues, validate, build the Puzzle."""
    clues: list[Clue] = []
    used_groups: set[str] = set()
    for group, items in raw_groups:
        group = clean_text(group) or "Clues"
        base = group
        n = 2
        while group.lower() in used_groups:  # two lists with the same title
            group = f"{base} {n}"
            n += 1
        used_groups.add(group.lower())

        labels = [label for label, _, _, _ in items]
        usable = all(re.fullmatch(r"[A-Za-z0-9]+", lab or "") for lab in labels)
        if not usable or len(set(l.lower() for l in labels)) != len(labels):
            labels = [str(i) for i in range(1, len(items) + 1)]  # e.g. every clue is "•"

        for label, (_, text, coords, enum) in zip(labels, items):
            if not coords:
                raise UnsupportedPuzzle(
                    "This puzzle has clues that are not tied to particular squares, "
                    "so it can't be played by voice yet.")
            missing = [c for c in coords if c not in cells]
            if missing:
                raise UnsupportedPuzzle("This puzzle file points a clue at squares that don't exist.")
            clues.append(Clue(id=f"{slugify(group)}:{label.lower()}", group=group, label=label,
                              text=clean_text(text), cells=coords, enumeration=enum))
    if not clues:
        raise UnsupportedPuzzle("This puzzle file has no clues in it.")
    return Puzzle(id=puzzle_id, title=meta.get("title") or puzzle_id,
                  author=meta.get("author", ""), copyright=meta.get("copyright", ""),
                  notes=meta.get("notes", ""), width=width, height=height,
                  cells=cells, blocks=blocks, clues=clues, fmt=fmt)


# ------------------------------------------------------------------------------ ipuz

def parse_ipuz(data: bytes, puzzle_id: str) -> Puzzle:
    text = data.decode("utf-8-sig").strip()
    wrapped = re.fullmatch(r"ipuz\((.*)\)\s*;?", text, re.S)  # old JSONP-style wrapper
    doc = json.loads(wrapped.group(1) if wrapped else text)

    kinds = [str(k) for k in doc.get("kind", [])]
    if not any("ipuz.org/crossword" in k for k in kinds):
        raise UnsupportedPuzzle("This file is not a crossword, so it can't be played here.")

    if doc.get("fakeclues"):
        raise UnsupportedPuzzle(
            "This variety puzzle rearranges its grid as you solve, so it can't be played by voice yet.")

    block = str(doc.get("block", "#"))
    empty = str(doc.get("empty", "0"))
    grid = doc["puzzle"]
    solution = doc.get("solution") or []
    height = int(doc.get("dimensions", {}).get("height") or len(grid))
    width = int(doc.get("dimensions", {}).get("width") or max(len(r) for r in grid))

    cells: dict[Coord, Cell] = {}
    blocks: set[Coord] = set()
    bars: dict[Coord, str] = {}
    for y, row in enumerate(grid, start=1):
        for x, raw in enumerate(row, start=1):
            style: dict = {}
            value = raw
            given = None
            if isinstance(raw, dict):
                style = raw.get("style") or {}
                value = raw.get("cell", empty)
                given = raw.get("value")
            if value is None:
                continue  # no square here at all
            if str(value) == block:
                blocks.add((x, y))
                continue
            number = None if str(value) in (empty, "0", "") else str(value)
            sol = _ipuz_solution(solution, x, y, block)
            cells[(x, y)] = Cell(
                x, y, solution=sol, number=number,
                circled=style.get("shapebg") == "circle",
                shaded=_is_shaded(style.get("color")) or bool(style.get("highlight")),
                given=str(given).upper() if isinstance(given, str) and given.strip() else None)
            if isinstance(style.get("barred"), str):
                bars[(x, y)] = style["barred"].upper()

    starts: dict[str, Coord] = {}
    for coord in sorted(cells, key=lambda c: (c[1], c[0])):
        num = cells[coord].number
        if num and num not in starts:
            starts[num] = coord

    def walk(start: Coord, dx: int, dy: int) -> list[Coord]:
        out = [start]
        x, y = start
        while True:
            nxt = (x + dx, y + dy)
            if nxt not in cells:
                break
            here, there = bars.get((x, y), ""), bars.get(nxt, "")
            if (dx and ("R" in here or "L" in there)) or (dy and ("B" in here or "T" in there)):
                break
            out.append(nxt)
            x, y = nxt
        return out

    raw_groups = []
    for key, items in (doc.get("clues") or {}).items():
        direction, _, display = str(key).partition(":")
        display = display or direction
        step = {"across": (1, 0), "down": (0, 1)}.get(direction.lower())
        parsed = []
        for item in items:
            enum = None
            coords: list[Coord] = []
            if isinstance(item, dict):
                label = str(item.get("label") or item.get("number") or "")
                clue_text = item.get("clue", "")
                enum = item.get("enumeration")
                coords = [(int(c[0]), int(c[1])) for c in item.get("cells") or []]
            elif isinstance(item, list) and len(item) >= 2:
                label, clue_text = str(item[0]), item[1]
            else:
                label, clue_text = "", item
            if not coords and step and label in starts:
                coords = walk(starts[label], *step)
            parsed.append((label, str(clue_text), coords, str(enum) if enum else None))
        if parsed:
            raw_groups.append((display, parsed))

    meta = {"title": clean_text(doc.get("title")), "author": clean_text(doc.get("author")),
            "copyright": clean_text(doc.get("copyright")),
            "notes": clean_text(doc.get("intro") or doc.get("notes"))}
    return _finish(puzzle_id, meta, width, height, cells, blocks, raw_groups, "ipuz")


def _ipuz_solution(solution: list, x: int, y: int, block: str) -> str | None:
    try:
        value = solution[y - 1][x - 1]
    except (IndexError, TypeError):
        return None
    if isinstance(value, dict):
        value = value.get("value")
    if not isinstance(value, str) or not value.strip() or value == block:
        return None
    return value.strip().upper()


# ------------------------------------------------------------------------------- JPZ

def _expand(spec: str | None) -> list[int]:
    """JPZ coordinates may be a single number or a range such as '3-7' or '7-3'."""
    if not spec:
        return []
    if "-" in spec:
        a, b = (int(p) for p in spec.split("-", 1))
        return list(range(a, b + 1)) if a <= b else list(range(a, b - 1, -1))
    return [int(spec)]


def _span(x_spec: str | None, y_spec: str | None) -> list[Coord]:
    xs, ys = _expand(x_spec), _expand(y_spec)
    if not xs or not ys:
        return []
    if len(xs) == 1:
        return [(xs[0], y) for y in ys]
    if len(ys) == 1:
        return [(x, ys[0]) for x in xs]
    return [(x, y) for y in ys for x in xs]


def parse_jpz(data: bytes, puzzle_id: str) -> Puzzle:
    if data[:2] == b"PK":  # JPZ is usually a zip holding one XML file
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = [n for n in archive.namelist() if not n.endswith("/")]
            if not names or archive.getinfo(names[0]).file_size > 20_000_000:
                raise UnsupportedPuzzle("This JPZ file could not be unpacked.")
            data = archive.read(names[0])
    if b"<!DOCTYPE" in data[:2000] or b"<!ENTITY" in data[:2000]:
        raise UnsupportedPuzzle("This JPZ file uses XML features that are not allowed here.")
    root = ElementTree.fromstring(data)
    for el in root.iter():  # drop namespaces so tags can be matched by plain name
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]

    rect = root if root.tag == "rectangular-puzzle" else root.find(".//rectangular-puzzle")
    if rect is None:
        raise UnsupportedPuzzle("This file doesn't contain a puzzle grid.")
    body = rect.find("crossword")
    if body is None:
        kinds = [c.tag for c in rect if c.tag != "metadata"]
        what = "an acrostic" if "acrostic" in kinds else "a different kind of puzzle"
        raise UnsupportedPuzzle(f"This is {what}, not a crossword, so it can't be played by voice yet.")
    grid = body.find("grid")
    if grid is None:
        raise UnsupportedPuzzle("This file doesn't contain a puzzle grid.")

    cells: dict[Coord, Cell] = {}
    blocks: set[Coord] = set()
    for el in grid.iter("cell"):
        x, y = int(el.get("x", "0")), int(el.get("y", "0"))
        kind = el.get("type", "letter")
        if kind == "block":
            blocks.add((x, y))
            continue
        if kind in ("void", "clue"):
            continue
        sol = (el.get("solution") or "").strip().upper() or None
        hint = el.get("solve-state") if el.get("hint") == "true" else None
        cells[(x, y)] = Cell(x, y, solution=sol, number=el.get("number"),
                             circled=el.get("background-shape") == "circle",
                             shaded=_is_shaded(el.get("background-color")),
                             given=hint.upper() if hint else None)

    words: dict[str, list[Coord]] = {}
    for el in body.iter("word"):
        coords = _span(el.get("x"), el.get("y"))
        for part in el.iter("cells"):
            coords.extend(_span(part.get("x"), part.get("y")))
        words[el.get("id", "")] = coords

    raw_groups = []
    for group in body.iter("clues"):
        title = group.find("title")
        name = clean_text("".join(title.itertext())) if title is not None else "Clues"
        parsed = []
        for el in group.iter("clue"):
            if el.get("is-link"):
                continue  # a pointer to another clue, not an entry of its own
            parsed.append((el.get("number") or "", "".join(el.itertext()),
                           list(words.get(el.get("word") or "", [])), el.get("format")))
        if parsed:
            raw_groups.append((name.title() if name.isupper() else name, parsed))

    md = rect.find("metadata")

    def meta_text(tag: str) -> str:
        el = md.find(tag) if md is not None else None
        return clean_text("".join(el.itertext())) if el is not None else ""

    instructions = body.find("instructions")
    notes = meta_text("description") or (
        clean_text("".join(instructions.itertext())) if instructions is not None else "")
    meta = {"title": meta_text("title"), "author": meta_text("creator"),
            "copyright": meta_text("copyright"), "notes": notes}
    width, height = int(grid.get("width", "0")), int(grid.get("height", "0"))
    return _finish(puzzle_id, meta, width, height, cells, blocks, raw_groups, "jpz")


# ---------------------------------------------------------------------------- entry

def parse_puzzle(data: bytes, filename: str) -> Puzzle:
    """Parse puzzle bytes, choosing the parser from the file name."""
    stem, _, ext = filename.rpartition(".")
    puzzle_id = slugify(stem or filename)
    ext = ext.lower()
    try:
        if ext == "ipuz":
            return parse_ipuz(data, puzzle_id)
        if ext == "jpz":
            return parse_jpz(data, puzzle_id)
    except UnsupportedPuzzle:
        raise
    except (ValueError, KeyError, TypeError, AttributeError, IndexError,
            zipfile.BadZipFile, ElementTree.ParseError) as exc:
        raise UnsupportedPuzzle(
            f"The puzzle file {filename} could not be read; it may be damaged.") from exc
    raise UnsupportedPuzzle(
        f"Files ending in .{ext} are not supported. This server plays .ipuz and .jpz puzzles.")
