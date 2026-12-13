"""Tests for the parser, the game engine and the spoken output.

The fixture is a tiny original puzzle, so the tests need no network:

    B A T #
    A R E A
    T E N T
"""

import json

import pytest

from voice_crossword_mcp import nexus, speech
from voice_crossword_mcp.game import Game, GameError
from voice_crossword_mcp.puzzle import UnsupportedPuzzle, parse_puzzle
from voice_crossword_mcp.store import Store

IPUZ = {
    "version": "http://ipuz.org/v2", "kind": ["http://ipuz.org/crossword#1"],
    "title": "Tiny Test", "author": "Test Author", "copyright": "© Test. CC BY 4.0.",
    "notes": "A <b>note</b> &amp; more", "dimensions": {"width": 4, "height": 3},
    "puzzle": [[1, 2, 3, "#"],
               [4, 0, {"cell": 0, "style": {"shapebg": "circle"}}, 5],
               [6, 0, 0, 0]],
    "solution": [["B", "A", "T", "#"], ["A", "R", "E", "A"], ["T", "E", "N", "T"]],
    "clues": {
        "Across": [[1, "Flying mammal"], [4, "Length times width"], [6, "Camper's shelter"]],
        "Down": [[1, "Cricket ___"], [2, "\"We ___ the champions\""], [3, "<i>X</i>, in Rome"],
                 [5, "@ sign"]],
    },
}

JPZ = """<?xml version="1.0" encoding="UTF-8"?>
<crossword-compiler xmlns="http://crossword.info/xml/crossword-compiler">
<rectangular-puzzle xmlns="http://crossword.info/xml/rectangular-puzzle">
<metadata><title>Tiny Test</title><creator>Test Author</creator>
<copyright>(c) Test</copyright><description>Read me first</description></metadata>
<crossword><grid width="4" height="3">
<cell x="1" y="1" solution="B" number="1"/><cell x="2" y="1" solution="A" number="2"/>
<cell x="3" y="1" solution="T" number="3"/><cell x="4" y="1" type="block"/>
<cell x="1" y="2" solution="A" number="4"/><cell x="2" y="2" solution="R"/>
<cell x="3" y="2" solution="E" background-shape="circle"/><cell x="4" y="2" solution="A" number="5"/>
<cell x="1" y="3" solution="T" number="6"/><cell x="2" y="3" solution="E"/>
<cell x="3" y="3" solution="N"/><cell x="4" y="3" solution="T"/>
</grid>
<word id="1" x="1-3" y="1"/><word id="2" x="1-4" y="2"/><word id="3" x="1-4" y="3"/>
<word id="4" x="1" y="1-3"/><word id="5"><cells x="2" y="1-3"/></word>
<word id="6"><cells x="3" y="1"/><cells x="3" y="2"/><cells x="3" y="3"/></word>
<word id="7" x="4" y="2-3"/>
<clues><title><b>Across</b></title>
<clue word="1" number="1">Flying mammal</clue><clue word="2" number="4">Length times width</clue>
<clue word="3" number="6">Camper's shelter</clue></clues>
<clues><title><b>Down</b></title>
<clue word="4" number="1">Cricket ___</clue><clue word="5" number="2">"We ___ the champions"</clue>
<clue word="6" number="3"><i>X</i>, in Rome</clue><clue word="7" number="5" format="2">@ sign</clue></clues>
</crossword></rectangular-puzzle></crossword-compiler>"""


def ipuz_bytes(**changes) -> bytes:
    return json.dumps({**IPUZ, **changes}).encode()


@pytest.fixture
def game() -> Game:
    return Game(parse_puzzle(ipuz_bytes(), "tiny_test.ipuz"), "tiny_test.ipuz")


def answers(puzzle) -> dict[str, str]:
    return {c.name: "".join(puzzle.cells[xy].solution for xy in c.cells) for c in puzzle.clues}


# ---------------------------------------------------------------------------- parsing

def test_ipuz_and_jpz_agree():
    a = parse_puzzle(ipuz_bytes(), "tiny_test.ipuz")
    b = parse_puzzle(JPZ.encode(), "tiny_test.jpz")
    expected = {"1 Across": "BAT", "4 Across": "AREA", "6 Across": "TENT",
                "1 Down": "BAT", "2 Down": "ARE", "3 Down": "TEN", "5 Down": "AT"}
    assert answers(a) == answers(b) == expected
    assert a.id == b.id == "tiny-test"
    assert a.is_standard and b.is_standard and a.has_solution and b.has_solution
    assert a.blocks == b.blocks == {(4, 1)}
    assert a.cells[(3, 2)].circled and b.cells[(3, 2)].circled


def test_metadata_is_cleaned_of_markup():
    p = parse_puzzle(ipuz_bytes(), "tiny_test.ipuz")
    assert p.notes == "A note & more"
    assert p.clue("down:3").text == "X, in Rome"
    assert parse_puzzle(JPZ.encode(), "t.jpz").notes == "Read me first"


def test_explicit_cells_make_a_variety_puzzle():
    clues = {"Rows": [{"number": "A", "clue": "Top", "cells": [[1, 1], [2, 1], [3, 1]]}],
             "Bends": [{"number": "1", "clue": "Corner", "cells": [[1, 1], [1, 2], [2, 2]]}]}
    p = parse_puzzle(ipuz_bytes(clues=clues), "v.ipuz")
    assert not p.is_standard
    assert answers(p) == {"Rows A": "BAT", "Bends 1": "BAR"}


def test_bars_end_an_entry():
    grid = [[{"cell": 1, "style": {"barred": "R"}}, 2, 3, "#"], [4, 0, 0, 5], [6, 0, 0, 0]]
    p = parse_puzzle(ipuz_bytes(puzzle=grid, clues={"Across": [[1, "one square"]]}), "b.ipuz")
    assert len(p.clues[0].cells) == 1


def test_duplicate_or_symbol_labels_become_ordinals():
    clues = {"Clues": [{"number": "•", "clue": "a", "cells": [[1, 1]]},
                       {"number": "•", "clue": "b", "cells": [[2, 1]]}]}
    p = parse_puzzle(ipuz_bytes(clues=clues), "d.ipuz")
    assert [c.name for c in p.clues] == ["Clues 1", "Clues 2"]


@pytest.mark.parametrize("data, name", [
    (b"not json at all", "bad.ipuz"),
    (b"<nope", "bad.jpz"),
    (ipuz_bytes(kind=["http://ipuz.org/sudoku#1"]), "sudoku.ipuz"),
    (ipuz_bytes(clues={"Clues": [[1, "no cells and no direction"]]}), "loose.ipuz"),
    (ipuz_bytes(fakeclues=True), "shifty.ipuz"),
    (JPZ.replace("crossword>", "acrostic>").encode(), "acrostic.jpz"),
    (b"anything", "puzzle.vpuz"),
])
def test_unplayable_files_fail_with_a_speakable_message(data, name):
    with pytest.raises(UnsupportedPuzzle) as err:
        parse_puzzle(data, name)
    assert str(err.value).endswith(".") and "Traceback" not in str(err.value)


def test_jpz_refuses_entity_declarations():
    evil = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]>' + JPZ.split("?>", 1)[1]
    with pytest.raises(UnsupportedPuzzle):
        parse_puzzle(evil.encode(), "evil.jpz")


# ----------------------------------------------------------------------------- speech

def test_patterns_fold_runs_of_blanks():
    assert speech.pattern([None, None, "A", None]) == "2 blanks, A, blank"
    assert speech.entry_state([None] * 5) == "5 letters, all blank."
    assert speech.entry_state(["S", None, None, "M"]) == "4 letters: S, 2 blanks, M."
    assert speech.entry_state(["A", "T"]) == "2 letters, filled in: A, T."
    assert speech.entry_state(["A", "T"], phonetic=True) == "2 letters, filled in: Alfa, Tango."
    assert speech.compact(["A", None, "ONE"]) == "A_[ONE]"


def test_fill_in_the_blank_clues_are_spoken_as_blank(game):
    assert game.read_clue("1 down")["say"] == "1 Down. Cricket blank. 3 letters, all blank."
    assert "underscore" not in game.read_clue("2 down")["say"] and "_" not in game.read_clue("2 down")["say"]


# ------------------------------------------------------------------------------- play

@pytest.mark.parametrize("said, name", [
    ("4 across", "4 Across"), ("4A", "4 Across"), ("4-Across", "4 Across"), ("across 4", "4 Across"),
    ("5 down", "5 Down"), ("5d", "5 Down"), ("clue 2 down", "2 Down"), ("down:3", "3 Down"),
    ("6", "6 Across"), (None, "1 Across"),
])
def test_clue_references_as_people_say_them(game, said, name):
    assert game.find_clue(said).name == name


def test_ambiguous_and_unknown_clue_references(game):
    with pytest.raises(GameError, match="1 Across or 1 Down"):
        game.find_clue("1")
    with pytest.raises(GameError, match="couldn't find"):
        game.find_clue("99 across")


def test_entering_spells_back_and_reports_changed_crossings(game):
    assert game.enter_answer("bat", "1 across")["say"] == "1 Across is now B, A, T."
    result = game.enter_answer("c a t", "1 Across")
    assert result["say"] == "1 Across is now C, A, T. That changed letter 1 of 1 Down from B to C."
    assert game.read_clue("1 down")["pattern"] == "C__"


def test_wrong_length_enters_nothing(game):
    with pytest.raises(GameError, match="5 letters, but 1 Across has 3 squares"):
        game.enter_answer("zebra", "1a")
    assert game.fill == {}


def test_check_names_wrong_letters_without_revealing(game):
    game.enter_answer("bit", "1a")
    result = game.check("clue", "1a")
    assert result["wrong_positions"] == [2] and result["say"] == "In 1 Across, letter 2 is wrong."
    assert "A" not in result["say"].replace("Across", "")
    whole = game.check("puzzle")
    assert whole["wrong_squares"] == 1 and "letter 2 of 1 Across" in whole["say"]
    game.check("clue", "1a", erase_wrong=True)
    assert game.read_clue("1a")["pattern"] == "B_T"


def test_reveal_letter_then_clue(game):
    assert game.reveal("letter", "4 across")["say"].startswith("Letter 1 of 4 Across is A.")
    result = game.reveal("clue", "4 across")
    assert result["entry"] == "AREA" and "spelled A, R, E, A" in result["say"]
    assert len(game.revealed) == 4


def test_erase_keeps_letters_of_finished_crossings(game):
    game.enter_answer("bat", "1 down")
    game.enter_answer("bat", "1 across")
    result = game.erase("1 across")
    assert result["kept_positions"] == [1] and result["pattern"] == "B__"
    assert game.erase("1 across", keep_crossing_letters=False)["pattern"] == "___"


def test_crossings_describe_the_other_entry(game):
    game.enter_answer("area", "4a")
    result = game.crossings("5 down")
    assert result["crossings"] == [{"position": 2, "letter": None, "crossing": "6 Across",
                                    "crossing_position": 4, "crossing_text": "Camper's shelter",
                                    "crossing_pattern": "____"}]
    assert result["say"].startswith("Letter 2 is letter 4 of 6 Across.")


def test_stepping_skips_filled_entries_and_wraps(game):
    game.enter_answer("area", "4a")
    assert game.read_clue("1 across", "next_unfilled")["clue"] == "6 Across"
    assert game.read_clue("1 across", "previous")["clue"] == "5 Down"


def test_listing_puts_nearly_done_entries_first(game):
    game.enter_answer("area", "4a")
    result = game.list_clues("partial", sort="most_filled", limit=2)
    assert result["total"] == 4 and result["has_more"] and result["next_offset"] == 2
    assert result["clues"][0]["clue"] == "5 Down"  # 1 of 2 letters beats 1 of 3


def test_grid_rows_are_described_in_words(game):
    assert game.describe_grid(1)["say"] == (
        "Row 1, left to right: 1 Across, 3 squares: 3 blanks; black square.")
    assert "12" not in game.describe_grid()["say"] and "11 letter squares" in game.describe_grid()["say"]


def test_circles_are_mentioned(game):
    assert game.read_clue("4 across")["say"].endswith("Letter 3 is circled.")


def test_completion_and_auto_check(game):
    game.set_options(auto_check=True)
    assert game.enter_answer("bat", "1a")["say"].endswith("That's correct.")
    assert "Letter 4 doesn't match" in game.enter_answer("ares", "4a")["say"]
    game.enter_answer("area", "4a")
    done = game.enter_answer("tent", "6a")
    assert done["say"].endswith("Congratulations!") and game.completed


def test_full_but_wrong_grid_says_so(game):
    for answer, clue in (("bat", "1a"), ("area", "4a"), ("text", "6a")):
        last = game.enter_answer(answer, clue)
    assert last["say"].endswith("The grid is full, but 1 square is wrong.")


def test_rebus_square_takes_several_letters():
    solution = [["B", "A", "T", "#"], ["A", "R", "E", "A"], ["T", "E", "N", "TEN"]]
    g = Game(parse_puzzle(ipuz_bytes(solution=solution), "r.ipuz"), "r.ipuz")
    assert g.enter_answer("tenten", "6 across")["entry"] == "TENTEN"
    assert g.check("clue", "6a")["correct"]
    g.set_letter(4, "t", "6a")  # first letter of a rebus is accepted too
    assert g.check("clue", "6a")["correct"]


# ----------------------------------------------------------------- saving and safety

def test_progress_survives_a_restart(tmp_path, game):
    store = Store(tmp_path)
    game.enter_answer("bat", "1a")
    game.set_options(phonetic_spelling=True)
    game.read_clue("5 down")
    store.save_game(game.to_state())
    store.cache_file("tiny_test.ipuz", ipuz_bytes())

    state = store.load_game(store.current_id())
    again = Game(parse_puzzle(store.find_file(state["source"]), state["source"]), state["source"], state)
    assert again.current == "down:5" and again.phonetic
    assert again.read_clue("1 across")["entry"] == "BAT"
    assert store.saved_games()[0]["progress"] == {"filled": 3, "squares": 11}


def test_store_ignores_unsafe_names(tmp_path):
    store = Store(tmp_path)
    assert store.find_file("../../etc/passwd") is None
    assert store.find_file("x.exe") is None
    assert store.load_game("../current") is None
    store.cache_file("../escape.ipuz", b"x")
    assert not (tmp_path.parent / "escape.ipuz").exists()


def test_downloads_are_limited_to_crossword_nexus():
    nexus.check_url("https://crosswordnexus.com/downloads/site_puzzles/a.ipuz")
    for bad in ("http://crosswordnexus.com/a.ipuz", "https://example.com/a.ipuz",
                "https://crosswordnexus.com.evil.net/a.ipuz", "file:///etc/passwd"):
        with pytest.raises(nexus.NexusError):
            nexus.check_url(bad)
    assert nexus.filename_from_url(
        "https://crosswordnexus.com/solve/?file=/downloads/site_puzzles/ladies_firsts.ipuz"
    ) == "ladies_firsts.ipuz"
