"""Files on disk: saved progress, downloaded puzzles, and the player's own puzzle folder.

Layout under the home folder (default ``~/.voice-crossword``, override with the
``VOICE_CROSSWORD_HOME`` environment variable)::

    games/<puzzle-id>.json   progress for each puzzle that has been opened
    cache/<file>             puzzle files downloaded from Crossword Nexus
    library/<file>           .ipuz / .jpz files the player dropped in by hand
    current.json             which puzzle was open last
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,120}\.(ipuz|jpz)", re.I)


def default_home() -> Path:
    return Path(os.environ.get("VOICE_CROSSWORD_HOME") or Path.home() / ".voice-crossword")


class Store:
    def __init__(self, home: Path | None = None) -> None:
        self.home = home or default_home()
        self.games = self.home / "games"
        self.cache = self.home / "cache"
        self.library = self.home / "library"
        for folder in (self.games, self.cache, self.library):
            folder.mkdir(parents=True, exist_ok=True)

    # -- small helpers --------------------------------------------------------------

    @staticmethod
    def _write(path: Path, data: bytes) -> None:
        """Write via a temp file so a crash never leaves half a save behind."""
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    @staticmethod
    def _read_json(path: Path) -> dict[str, Any] | None:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    # -- puzzle files ---------------------------------------------------------------

    def find_file(self, filename: str) -> bytes | None:
        """Look for a puzzle file by name: the player's library first, then the cache."""
        if not SAFE_NAME.fullmatch(filename):
            return None
        for folder in (self.library, self.cache):
            for candidate in folder.iterdir():
                if candidate.is_file() and candidate.name.lower() == filename.lower():
                    return candidate.read_bytes()
        return None

    def cache_file(self, filename: str, data: bytes) -> None:
        if SAFE_NAME.fullmatch(filename):
            self._write(self.cache / filename, data)

    def library_files(self) -> list[str]:
        return sorted(p.name for p in self.library.iterdir()
                      if p.is_file() and SAFE_NAME.fullmatch(p.name))

    # -- progress -------------------------------------------------------------------

    def save_game(self, state: dict[str, Any]) -> None:
        puzzle_id = state["puzzle_id"]
        self._write(self.games / f"{puzzle_id}.json",
                    json.dumps(state, ensure_ascii=False, indent=1).encode("utf-8"))
        self._write(self.home / "current.json", json.dumps({"puzzle_id": puzzle_id}).encode())

    def load_game(self, puzzle_id: str) -> dict[str, Any] | None:
        if not re.fullmatch(r"[a-z0-9\-]{1,120}", puzzle_id):
            return None
        return self._read_json(self.games / f"{puzzle_id}.json")

    def delete_game(self, puzzle_id: str) -> None:
        if re.fullmatch(r"[a-z0-9\-]{1,120}", puzzle_id):
            (self.games / f"{puzzle_id}.json").unlink(missing_ok=True)

    def current_id(self) -> str | None:
        pointer = self._read_json(self.home / "current.json")
        return pointer.get("puzzle_id") if pointer else None

    def saved_games(self) -> list[dict[str, Any]]:
        """Every saved game, most recently played first."""
        out = [state for path in self.games.glob("*.json")
               if (state := self._read_json(path)) and state.get("puzzle_id")]
        out.sort(key=lambda s: s.get("updated") or 0, reverse=True)
        return out
