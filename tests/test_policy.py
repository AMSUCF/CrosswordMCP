"""Tests for the design switches: ask before overwriting, and gated reveals."""

import pytest

from voice_crossword_mcp.game import Game, GameError
from voice_crossword_mcp.policy import Policy
from voice_crossword_mcp.puzzle import parse_puzzle

from test_engine import ipuz_bytes


def make(**policy) -> Game:
    return Game(parse_puzzle(ipuz_bytes(), "tiny_test.ipuz"), "tiny_test.ipuz", policy=Policy(**policy))


def test_default_policy_keeps_announce_and_prompt():
    game = make()
    assert game.policy == Policy("announce", "prompt")
    game.enter_answer("BAT", "1 down")
    result = game.enter_answer("RAT", "1 across")
    assert result["ok"] and "changed letter 1 of 1 Down from B to R" in result["say"]


def test_ask_policy_refuses_until_overwrite_is_confirmed():
    game = make(overwrite="ask")
    game.enter_answer("BAT", "1 down")
    asked = game.enter_answer("RAT", "1 across")
    assert not asked["ok"] and asked["needs_confirmation"]
    assert "would change letter 1 of 1 Down from B to R" in asked["say"]
    assert "Nothing was entered" in asked["say"]
    assert game.describe(game.find_clue("1 across"))["pattern"] == "B__"
    done = game.enter_answer("RAT", "1 across", overwrite=True)
    assert done["ok"] and done["entry"] == "RAT"


def test_ask_policy_lets_through_entries_that_agree_or_fill_blanks():
    game = make(overwrite="ask")
    game.enter_answer("BAT", "1 down")
    assert game.enter_answer("BAT", "1 across")["ok"]
    assert game.enter_answer("AREA", "4 across")["ok"]


def test_ask_policy_covers_single_letters():
    game = make(overwrite="ask")
    game.enter_answer("BAT", "1 down")
    asked = game.set_letter(1, "C", "1 across")
    assert asked["needs_confirmation"] and game.fill[(1, 1)] == "B"
    assert game.set_letter(1, "C", "1 across", overwrite=True)["ok"] and game.fill[(1, 1)] == "C"


def test_confirm_policy_gates_whole_answers_but_not_letters():
    game = make(reveals="confirm")
    asked = game.reveal("clue", "4 across")
    assert asked["needs_confirmation"] and "AREA" not in asked["say"]
    assert not any(game.fill.get(c) for c in game.find_clue("4 across").cells)
    assert game.reveal("letter", "4 across")["ok"]
    assert game.reveal("clue", "4 across", confirm=True)["entry"] == "AREA"
    asked = game.reveal("puzzle")
    assert asked["needs_confirmation"] and "whole solution" in asked["say"]


def test_letters_policy_refuses_whole_answers():
    game = make(reveals="letters")
    with pytest.raises(GameError, match="one letter at a time"):
        game.reveal("clue", "4 across", confirm=True)
    with pytest.raises(GameError):
        game.reveal("puzzle", confirm=True)
    assert game.reveal("letter", "4 across")["ok"]


def test_policy_from_env_and_bad_values():
    assert Policy.from_env({"VOICE_CROSSWORD_OVERWRITE": "ASK", "VOICE_CROSSWORD_REVEALS": "letters"}) == \
        Policy("ask", "letters")
    assert Policy.from_env({}) == Policy()
    with pytest.raises(ValueError):
        Policy(overwrite="sometimes")
