"""Switches for two design choices, so they can be compared head to head.

``overwrite``
    What happens when an entry would change a letter that also belongs to another entry.
    ``announce`` (default) writes it and says what changed. ``ask`` writes nothing and asks
    first; the agent passes ``overwrite=true`` once the player agrees.

``reveals``
    How far ``crossword_reveal`` will go. ``prompt`` (default) leaves the decision to the host
    prompt, so whole answers and the full solution are one call away. ``confirm`` makes the
    engine refuse a whole-answer or full-solution reveal until the agent passes
    ``confirm=true``. ``letters`` only ever reveals single letters.

Set them with ``VOICE_CROSSWORD_OVERWRITE`` / ``VOICE_CROSSWORD_REVEALS`` or the
``--overwrite`` / ``--reveals`` command-line flags. The defaults keep the original behaviour.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

OVERWRITE_MODES = ("announce", "ask")
REVEAL_MODES = ("prompt", "confirm", "letters")


@dataclass(frozen=True)
class Policy:
    overwrite: str = "announce"
    reveals: str = "prompt"

    def __post_init__(self) -> None:
        if self.overwrite not in OVERWRITE_MODES:
            raise ValueError(f"overwrite must be one of {OVERWRITE_MODES}, not {self.overwrite!r}")
        if self.reveals not in REVEAL_MODES:
            raise ValueError(f"reveals must be one of {REVEAL_MODES}, not {self.reveals!r}")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Policy:
        env = os.environ if env is None else env
        return cls(overwrite=(env.get("VOICE_CROSSWORD_OVERWRITE") or "announce").strip().lower(),
                   reveals=(env.get("VOICE_CROSSWORD_REVEALS") or "prompt").strip().lower())

    @property
    def label(self) -> str:
        return f"overwrite={self.overwrite},reveals={self.reveals}"
