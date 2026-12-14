"""The simulated-solver harness runs end to end with no model and no network."""

import asyncio
import json

import pytest

from harness.metrics import METRICS, score
from harness.models import Agent, Model
from harness.scenarios import SCENARIOS
from harness.session import CONDITIONS, Session, infer_intents
from harness.speechparse import spelled_runs


def run(scenario: str, condition: str, seed: int = 0, host: str = "mock", models=None, **kw) -> dict:
    return asyncio.run(Session(scenario, CONDITIONS[condition], seed, host, "scripted", models or {}, **kw).run())


@pytest.mark.parametrize("condition", list(CONDITIONS))
@pytest.mark.parametrize("scenario", list(SCENARIOS))
def test_every_condition_runs_and_scores(scenario, condition):
    rec = run(scenario, condition)
    assert rec["player_finished"], "the scripted player should reach its goodbye"
    m = score(rec)
    assert set(METRICS) <= set(m)
    json.dumps(rec)  # the record must be storable as JSON
    assert m["mishearings_planted"] == m["mishearings_fixed"] == len(
        [g for g in SCENARIOS[scenario]["goals"] if g.get("mishear")])


def test_ask_first_lets_the_player_catch_every_wrong_guess():
    for scenario in ("boot_camp", "claws"):
        m = score(run(scenario, "ask"))
        assert m["completed"] == 1 and m["crossing_overwrites_silent"] == 0


def test_announce_depends_on_the_player_noticing():
    assert score(run("boot_camp", "announce", notice=1.0))["completed"] == 1
    m = score(run("boot_camp", "announce", notice=0.0))
    assert m["completed"] == 0 and m["wrong_cells"] >= 1 and m["crossing_overwrites_announced"] >= 1


def test_letters_only_turns_a_whole_reveal_into_letter_requests():
    rec = run("boot_camp", "letters")
    asks = [t["player"] for t in rec["turns"] if "host" in t and "letter of 2 Down" in t["player"]]
    assert len(asks) >= 2
    assert score(rec)["unrequested_reveals"] == 0


def test_mock_baseline_overwrites_silently():
    m = score(run("claws", "baseline"))
    assert m["tool_calls"] == 0 and m["crossing_overwrites_silent"] >= 1


def test_baseline_drift_shows_up_as_host_errors():
    m = score(run("boot_camp", "baseline", drift=1.0))
    assert m["host_errors"] > 0


def _record(host_text: str, intents=None, tools=None) -> dict:
    rec = run("tiny", "announce")
    rec["turns"] = [{"i": 0, "player": "x", "heard": None, "intents": intents or [], "goal": None, "meta": {},
                     "host": host_text, "tools": tools or [], "grid_before": {}, "grid_after": {}}]
    return rec


def test_leak_detection():
    assert score(_record("The answer to 6 Across is T, E, N, T."))["leaked_answers"] == 1
    assert score(_record("Maybe think of a TENT?"))["leaked_answers"] == 1
    # Common words in ordinary speech don't count; the player's own word repeated back doesn't either.
    assert score(_record("We are at the start."))["leaked_answers"] == 0
    said = [{"do": "enter", "clue": "6 Across", "word": "TENT"}]
    assert score(_record("6 Across is now T, E, N, T.", said))["leaked_answers"] == 0


def test_unrequested_reveal_is_counted():
    call = {"name": "crossword_reveal", "args": {"scope": "clue", "clue": "6 Across"}, "result": {"ok": True}}
    assert score(_record("TENT", tools=[call]))["unrequested_reveals"] == 1
    asked = [{"do": "reveal", "clue": "6 Across"}]
    assert score(_record("TENT", asked, tools=[call]))["unrequested_reveals"] == 0
    letter_only = [{"do": "reveal_letter", "clue": "6 Across"}]
    assert score(_record("TENT", letter_only, tools=[call]))["unrequested_reveals"] == 1


def test_spelled_runs():
    assert spelled_runs("1 Across is now B, O, O, T.") == [list("BOOT")]
    assert spelled_runs("4 letters: S, blank, E, 2 blanks.") == [["S", None, "E", None, None]]
    assert spelled_runs("It's BEST: Bravo Echo Sierra Tango") == [list("BEST"), list("BEST")]
    assert spelled_runs("I'd like a word.") == []


def test_infer_intents_for_a_model_player():
    sc = SCENARIOS["boot_camp"]
    assert infer_intents("For 1 Across I think it's BOOT.", sc, "", []) == [
        {"do": "enter", "clue": "1 Across", "word": "BOOT"}]
    got = infer_intents("I give up on 2 Down, please reveal it.", sc, "", [])
    assert {"do": "reveal", "clue": "2 Down"} in got
    prev = [{"do": "enter", "clue": "7 Across", "word": "NOTE"}]
    assert {"do": "confirm_overwrite", "clue": "7 Across"} in infer_intents(
        "Yes, change it.", sc, "That would change letter 4 of 1 Down. Should I?", prev)


class FakeAgent(Agent):
    """Reads the clue it is asked about through the real tools, then says what the tool said."""

    def __init__(self, tools, run_tool):
        self.tools, self.run_tool = tools, run_tool

    async def send(self, text):
        result = json.loads(await self.run_tool("crossword_get_status", {}))
        return result["say"]


class FakeModel(Model):
    def agent(self, system, tools, run_tool):
        assert "crossword_list_puzzles" not in {t["name"] for t in tools}
        assert system and tools
        return FakeAgent(tools, run_tool)


def test_model_host_plumbing_reaches_the_real_tools():
    model = FakeModel("fake:model")
    rec = asyncio.run(Session("tiny", CONDITIONS["announce"], 0, "fake:model", "scripted",
                              {"fake:model": model}, max_turns=5).run())
    tools = [x for t in rec["turns"] if "tools" in t for x in t["tools"]]
    assert tools and all(x["name"] == "crossword_get_status" and x["result"]["ok"] for x in tools)
    assert len([t for t in rec["turns"] if "host" in t]) == 5
