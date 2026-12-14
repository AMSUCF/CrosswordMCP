"""Voice Crossword MCP server.

Tools that let a voice agent host a crossword for someone who can't see the grid.
Puzzles come from Crossword Nexus (crosswordnexus.com) or from the player's own
folder of .ipuz / .jpz files. Run with ``voice-crossword-mcp`` (stdio) or
``voice-crossword-mcp --http`` (Streamable HTTP for remote voice agents).
"""

import argparse
import contextvars
import functools
import hmac
import json
import os
import re
import secrets
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field

from . import nexus, speech
from .game import Game, GameError
from .policy import OVERWRITE_MODES, REVEAL_MODES, Policy
from .puzzle import UnsupportedPuzzle, parse_puzzle, slugify
from .store import SAFE_NAME, Store, default_home

HOST_GUIDE = """\
You are hosting a crossword for a player who solves entirely by ear and cannot see a \
screen. Every tool result has a `say` field written to be spoken: say it, and never read \
out JSON, field names or underscores. Give one clue at a time, then wait. After the player \
answers, enter it and spell back what was entered. Never reveal or guess answers unless \
asked. Start each conversation by calling crossword_start.

More detail:
- There is no grid for the player to look at, so everything they know about the puzzle \
comes from what you say. Keep each turn short: the clue's name, the clue, its length, and \
any letters already in place.
- Spell back every entry, because speech recognition mishears words and the player cannot \
see the result. If `say` mentions that a crossing letter changed, say that too.
- Turn dictated letters into letters before calling a tool: "B as in boy" is B, and \
"seventeen across" is "17 across". If the player has trouble telling letters apart by ear, \
switch on phonetic spelling with crossword_set_options.
- If the player wants a hint, offer the choices: hear the crossing clues \
(crossword_get_crossings), reveal one letter (crossword_reveal), or get a nudge from you \
that does not give the answer away.
- Ask before revealing a whole puzzle, erasing mistakes in bulk, or restarting.
- When a puzzle opens, read the constructor's note in full (variety puzzles depend on \
it) and read the copyright line once.
- If a result has "ok": false, nothing went wrong with the connection: tell the player \
what `say` says and help them fix it.
- Never ask the player to look at, tap or type anything. If something needs a screen, say \
so plainly and suggest they ask whoever set this up.
"""

mcp = MCPServer(
    "voice_crossword_mcp",
    title="Voice Crossword",
    description="Solve crosswords from Crossword Nexus by voice, without seeing the grid.",
    instructions=HOST_GUIDE,
)

# One saved set of games per player. Locally there is a single player, "default". Over
# HTTP each access token names a player, so a tester never disturbs the real player's games.
_player: contextvars.ContextVar[str] = contextvars.ContextVar("player", default="default")
_stores: dict[str, Store] = {}
_games: dict[str, Game] = {}
PLAYER_HEADER = "x-crossword-player"
# Design switches (see policy.py). Read from the environment; --overwrite / --reveals override.
POLICY = Policy.from_env()

ClueRef = Annotated[str | None, Field(
    description="Which clue, as the player would say it: '17 Across', '17A', '5 down', or "
                "'Rows B' in a variety puzzle. Leave out to use the clue the player is on.",
    max_length=60)]
Position = Annotated[int, Field(description="Letter position within the entry, counting from 1.", ge=1, le=60)]


def store() -> Store:
    name = _player.get()
    if name not in _stores:
        home = default_home()
        _stores[name] = Store(home if name == "default" else home / "players" / name)
    return _stores[name]


def game() -> Game:
    """The current player's open game, reloaded from disk after a restart."""
    name = _player.get()
    if name not in _games:
        state = store().load_game(store().current_id() or "")
        data = store().find_file(state["source"]) if state and state.get("source") else None
        if not state or data is None:
            raise GameError("No puzzle is open yet. Ask me to list puzzles, or name one to open.")
        _games[name] = Game(parse_puzzle(data, state["source"]), state["source"], state, policy=POLICY)
    return _games[name]


def voiced(fn):  # noqa: ANN001, ANN201
    """Pick the player, turn expected problems into a spoken result, and save after every call."""
    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        ctx = kwargs.get("ctx")
        headers = getattr(ctx, "headers", None) or {}
        token = _player.set(headers.get(PLAYER_HEADER) or "default")
        try:
            return await fn(*args, **kwargs)
        except (GameError, UnsupportedPuzzle, nexus.NexusError) as exc:
            return {"ok": False, "say": str(exc)}
        finally:
            if _player.get() in _games:
                store().save_game(_games[_player.get()].to_state())
            _player.reset(token)
    return wrapper


READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
READ_WEB = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
ERASE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False)


# ---------------------------------------------------------------------- starting up

@mcp.tool(name="crossword_start", title="Start here: begin or resume a crossword session", annotations=READ)
@voiced
async def crossword_start(ctx: Context) -> dict[str, Any]:
    """Call this first, once, at the start of every conversation about crosswords.

    Returns `how_to_host` (how to run the game for a player who cannot see a screen;
    follow it for the whole conversation) and `say`, a spoken welcome: either a recap
    of the puzzle in progress with the clue the player was on, or an offer to pick a
    new puzzle. Takes no arguments and changes nothing.
    """
    try:
        intro = game().intro(resumed=True)
        say = "Welcome back. " + intro["say"]
        extra = {k: v for k, v in intro.items() if k not in ("ok", "say")}
    except GameError:
        saved = len(store().saved_games())
        say = ("Welcome. There's no puzzle in progress. I can read you the newest crosswords from "
               "Crossword Nexus, or you can ask for one by number or name.")
        extra = {"puzzle_in_progress": False, "saved_puzzles": saved}
    return {"ok": True, "how_to_host": HOST_GUIDE, **extra, "say": say}


# --------------------------------------------------------------------- finding puzzles

@mcp.tool(name="crossword_list_puzzles", title="List puzzles to play", annotations=READ_WEB)
@voiced
async def crossword_list_puzzles(
    ctx: Context,
    where: Annotated[Literal["crossword_nexus", "saved", "library"], Field(
        description="'crossword_nexus' browses the Crossword Nexus blog, newest first. 'saved' lists "
                    "puzzles the player has already started. 'library' lists puzzle files in the "
                    "player's own folder.")] = "crossword_nexus",
    search: Annotated[str | None, Field(
        description="Words to look for in Crossword Nexus puzzle titles and posts, e.g. 'fruit'.",
        max_length=80)] = None,
    kind: Annotated[Literal["crossword", "variety", "any"], Field(
        description="Crossword Nexus only. 'crossword' is ordinary Across/Down puzzles; 'variety' is "
                    "other grid puzzles, only some of which can be played by voice.")] = "crossword",
    limit: Annotated[int, Field(description="How many to return. Keep it small; it is read aloud.", ge=1, le=20)] = 5,
    offset: Annotated[int, Field(description="How many to skip, for the next page.", ge=0)] = 0,
) -> dict[str, Any]:
    """Find a puzzle to play: browse Crossword Nexus, or list saved games or local files.

    Returns puzzles with the value to pass to crossword_open_puzzle as `source`
    (a Crossword Nexus puzzle number or a file name), plus `say` to read aloud.
    Does not open anything.
    """
    if where == "saved":
        games = store().saved_games()
        page = games[offset:offset + limit]
        items = [{"source": g["puzzle_id"], "title": g.get("title", g["puzzle_id"]),
                  "squares_filled": g.get("progress", {}).get("filled"),
                  "squares": g.get("progress", {}).get("squares"),
                  "finished": bool(g.get("completed"))} for g in page]
        if not games:
            say = "You haven't started any puzzles yet."
        else:
            lines = [f"{i['title']}, " + ("finished" if i["finished"] else
                     f"{i['squares_filled']} of {i['squares']} squares filled") for i in items]
            say = f"You have {speech.plural(len(games), 'saved puzzle')}. " + ". ".join(lines) + "."
        return _page(items, len(games), offset, say)

    if where == "library":
        files = store().library_files()
        page = files[offset:offset + limit]
        say = (f"Your puzzle folder has {speech.plural(len(files), 'file')}: {speech.join(page)}."
               if files else f"Your puzzle folder is empty. It is at {store().library}.")
        return _page([{"source": f} for f in page], len(files), offset, say)

    found = await nexus.list_posts(search=search, kind=kind, limit=limit, offset=offset)
    items, lines, unplayable = [], [], 0
    for post in found["posts"]:
        if not post["files"] or set(post["types"]) & nexus.UNPLAYABLE_TYPES:
            unplayable += 1
            continue
        label = f"Puzzle {post['number']}" if post["number"] else "Puzzle"
        extra = [t for t in post["types"] if t not in ("Crosswords", "Variety Puzzles")]
        line = f"{label}, {post['title']}"
        if extra:
            line += f", type {speech.join(extra)}"
        if len(post["files"]) > 1:
            line += f", in {len(post['files'])} versions"
        lines.append(f"{line}, from {post['date']}")
        items.append({"source": str(post["number"]) if post["number"] and len(post["files"]) == 1
                      else post["files"][0], "number": post["number"], "title": post["title"],
                      "date": post["date"], "types": post["types"], "files": post["files"]})
    one, many = {"crossword": ("crossword", "crosswords"), "variety": ("variety puzzle", "variety puzzles"),
                 "any": ("puzzle", "puzzles")}[kind]
    matching = f" matching {search}" if search else ""
    if not found["posts"]:
        say = f"Crossword Nexus has no {many}{matching}." if offset == 0 else f"There are no more {many} to list."
    else:
        say = f"Crossword Nexus has {speech.plural(found['total'], one, many)}{matching}."
        if items:
            lead = ("" if len(items) == found["total"] else
                    f"Here are {len(items)}, newest first: " if offset == 0 else f"Here are the next {len(items)}: ")
            say += " " + lead + ". ".join(lines) + "."
        if unplayable:
            say += (f" {speech.plural(unplayable, 'other')} on this page "
                    f"{'is' if unplayable == 1 else 'are'} a kind I can't play by voice.")
        if kind != "crossword" and items:
            say += " Some variety puzzles can't be played by voice; I'll tell you when you open one."
    result = _page(items, found["total"], offset, say)
    seen = offset + found["raw_count"]
    result.update(has_more=seen < found["total"], next_offset=seen if seen < found["total"] else None)
    return result


def _page(items: list[dict[str, Any]], total: int, offset: int, say: str) -> dict[str, Any]:
    more = offset + len(items) < total
    return {"ok": True, "total": total, "count": len(items), "offset": offset, "has_more": more,
            "next_offset": offset + len(items) if more else None, "puzzles": items, "say": say}


async def _load_file(filename: str) -> tuple[str, bytes]:
    if not SAFE_NAME.fullmatch(filename):
        ext = filename.rsplit(".", 1)[-1].lower()
        raise UnsupportedPuzzle(f"That puzzle is a .{ext} file. I can play .ipuz and .jpz puzzles.")
    data = store().find_file(filename)
    if data is None:
        data = await nexus.download_puzzle(filename)
        store().cache_file(filename, data)
    return filename, data


async def _resolve(source: str) -> tuple[str, bytes]:
    """Work out which puzzle file the player means and fetch its bytes."""
    text = source.strip()
    if re.match(r"https?://", text, re.I) or text.startswith("/"):
        if text.lower().startswith("http"):
            nexus.check_url(text.replace("http://", "https://", 1))
        name = nexus.filename_from_url(text)
        if not name:
            raise nexus.NexusError("That link doesn't point to a Crossword Nexus puzzle file.")
        return await _load_file(name)
    if re.fullmatch(r"[A-Za-z0-9_.\-]+\.[A-Za-z]{3,4}", text):
        return await _load_file(text)
    saved = store().load_game(slugify(text))
    if saved and saved.get("source"):
        return await _load_file(saved["source"])

    number = re.fullmatch(r"(?:puzzle\s*)?(?:#|number\s*)?\s*(\d{1,4})", text, re.I)
    if number:
        n = int(number.group(1))
        found = await nexus.list_posts(search=f"Puzzle #{n}", kind="any", limit=10)
        posts = [p for p in found["posts"] if p["number"] == n]
        missing = f"I couldn't find Crossword Nexus puzzle number {n}."
    else:
        found = await nexus.list_posts(search=text, kind="any", limit=5)
        wanted = slugify(text)
        exact = [p for p in found["posts"] if slugify(p["title"]) == wanted]
        posts = exact or found["posts"]
        missing = f"I couldn't find a Crossword Nexus puzzle matching {text}."
    if not posts:
        raise nexus.NexusError(missing)
    playable = [p for p in posts if p["files"]]
    if not playable:
        kinds = speech.join(posts[0]["types"]) or "variety"
        raise UnsupportedPuzzle(f"{posts[0]['title']} is a {kinds} puzzle in a format I can't play by voice.")
    if len(playable) > 1:
        names = speech.join([f"puzzle {p['number']}, {p['title']}" if p["number"] else p["title"]
                             for p in playable]).replace(" and ", " or ")
        raise GameError(f"I found {len(playable)} puzzles that match: {names}. Which one?")
    files = playable[0]["files"]
    if len(files) > 1:
        raise GameError(f"{playable[0]['title']} comes in {len(files)} versions: "
                        f"{speech.join(files).replace(' and ', ' or ')}. Which file should I open?")
    return await _load_file(files[0])


@mcp.tool(name="crossword_open_puzzle", title="Open or resume a puzzle",
          annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                      idempotent_hint=False, open_world_hint=True))
@voiced
async def crossword_open_puzzle(
    ctx: Context,
    source: Annotated[str | None, Field(
        description="What to open: a Crossword Nexus puzzle number ('160'), a title ('Ladies' Firsts'), "
                    "a file name ('ladies_firsts.ipuz'), a crosswordnexus.com link, or a `source` value "
                    "from crossword_list_puzzles. Leave out to resume the most recent puzzle.",
        max_length=300)] = None,
    restart: Annotated[bool, Field(
        description="True wipes saved progress on this puzzle and starts it fresh. Confirm with the "
                    "player first.")] = False,
) -> dict[str, Any]:
    """Open a puzzle and make it the current one, resuming saved progress if there is any.

    Returns the title, author, copyright line, constructor's note, progress and the
    clue the player is on. `say` is a full spoken introduction. If several puzzles
    or files match, returns "ok": false with a question to ask the player.
    """
    if source is None or not source.strip():
        if restart:
            raise GameError("Tell me which puzzle to restart.")
        return game().intro(resumed=True)
    filename, data = await _resolve(source)
    puzzle = parse_puzzle(data, filename)
    name = _player.get()
    if name in _games:
        store().save_game(_games[name].to_state())
    if restart:
        store().delete_game(puzzle.id)
    state = store().load_game(puzzle.id)
    _games[name] = Game(puzzle, filename, state, policy=POLICY)
    return _games[name].intro(resumed=bool(state and state.get("fill")))


# ---------------------------------------------------------------------------- reading

@mcp.tool(name="crossword_get_status", title="Progress report", annotations=READ)
@voiced
async def crossword_get_status(ctx: Context) -> dict[str, Any]:
    """Report where the player stands: puzzle title, squares and clues filled, current clue, settings.

    Use for "how am I doing?" or "what puzzle is this?". Also returns the constructor's
    note and copyright line so they can be re-read on request.
    """
    return game().status()


@mcp.tool(name="crossword_read_clue", title="Read a clue", annotations=READ)
@voiced
async def crossword_read_clue(
    ctx: Context,
    clue: ClueRef = None,
    step: Annotated[Literal["stay", "next", "previous", "next_unfilled", "previous_unfilled"], Field(
        description="Move relative to `clue` (or the current clue) before reading: 'next' and 'previous' "
                    "go in clue-list order; 'next_unfilled' skips entries that are completely filled.")] = "stay",
) -> dict[str, Any]:
    """Read one clue aloud with its length and the letters already in place, and make it the current clue.

    Use for "read 17 across", "next clue", "repeat that", "what do I have for 5 down?".
    Returns clue name, clue text, length, pattern ('_A__E'; underscores are empty squares)
    and status ('blank', 'partial' or 'filled'). Never includes the answer.
    """
    return game().read_clue(clue, step)


@mcp.tool(name="crossword_list_clues", title="List clues by how filled they are", annotations=READ)
@voiced
async def crossword_list_clues(
    ctx: Context,
    status: Annotated[Literal["unfilled", "partial", "blank", "filled", "all"], Field(
        description="'partial' = some letters in place (good next targets); 'blank' = nothing yet; "
                    "'unfilled' = blank or partial; 'filled' = complete.")] = "unfilled",
    group: Annotated[str | None, Field(
        description="Limit to one clue list, e.g. 'Across' or 'Down'.", max_length=40)] = None,
    sort: Annotated[Literal["puzzle_order", "most_filled"], Field(
        description="'most_filled' puts the entries closest to done first.")] = "puzzle_order",
    limit: Annotated[int, Field(description="How many clues to return. Keep it small; it is read aloud.", ge=1, le=30)] = 5,
    offset: Annotated[int, Field(description="How many to skip, for the next page.", ge=0)] = 0,
) -> dict[str, Any]:
    """List several clues at once, filtered by how complete they are.

    This stands in for glancing over the grid: use it for "where should I go next?",
    "what's nearly done?" (status 'partial', sort 'most_filled') or "what's left?".
    Returns each clue's name, text, length and pattern, with pagination fields.
    """
    return game().list_clues(status, group, sort, limit, offset)


@mcp.tool(name="crossword_get_crossings", title="Hear the crossing clues", annotations=READ)
@voiced
async def crossword_get_crossings(
    ctx: Context,
    clue: ClueRef = None,
    position: Annotated[int | None, Field(
        description="One letter position (from 1) to get the crossing for. Leave out for several.", ge=1, le=60)] = None,
    only_blank: Annotated[bool, Field(
        description="True (default) covers only the squares still empty; false covers every square.")] = True,
) -> dict[str, Any]:
    """For an entry's squares, say which other clue crosses each one, with that clue's text and letters.

    Use when the player is stuck and wants to work the crossings, or asks "what
    crosses the third letter?". Makes `clue` the current clue.
    """
    return game().crossings(clue, position, only_blank)


@mcp.tool(name="crossword_describe_grid", title="Describe the grid layout", annotations=READ)
@voiced
async def crossword_describe_grid(
    ctx: Context,
    row: Annotated[int | None, Field(
        description="A row number (1 is the top) to hear square by square. Leave out for an overview.", ge=1, le=60)] = None,
) -> dict[str, Any]:
    """Describe the grid in words: its size and shape, or one row with its entries, black squares and letters.

    Use when the player wants a mental picture of the layout or asks what is in a row.
    """
    return game().describe_grid(row)


# ---------------------------------------------------------------------------- writing

@mcp.tool(name="crossword_enter_answer", title="Enter an answer", annotations=WRITE)
@voiced
async def crossword_enter_answer(
    ctx: Context,
    answer: Annotated[str, Field(
        description="The whole answer, e.g. 'SPAM' or 'ice cream'. Spaces and punctuation are ignored.",
        min_length=1, max_length=120)],
    clue: ClueRef = None,
    overwrite: Annotated[bool, Field(
        description="Pass true only after the player has agreed to change crossing letters that a "
                    "previous result asked about (\"needs_confirmation\").")] = False,
) -> dict[str, Any]:
    """Write a whole answer into an entry, replacing whatever was there.

    The answer must have exactly as many letters as the entry has squares; otherwise
    nothing is written and `say` explains the mismatch. `say` spells back what was
    entered, mentions any crossing letters it changed, says whether it is right if
    check-as-you-go is on, and announces when the puzzle is complete. If the server is
    set to ask before changing crossing letters, a conflicting entry returns "ok": false
    with "needs_confirmation": true and a question in `say`; ask the player, and only if
    they agree, call again with overwrite true.
    """
    return game().enter_answer(answer, clue, overwrite)


@mcp.tool(name="crossword_set_letter", title="Enter one letter", annotations=WRITE)
@voiced
async def crossword_set_letter(
    ctx: Context,
    position: Position,
    letter: Annotated[str, Field(description="The letter to put in that square, e.g. 'A'.", min_length=1, max_length=10)],
    clue: ClueRef = None,
    overwrite: Annotated[bool, Field(
        description="Pass true only after the player has agreed to change a crossing letter that a "
                    "previous result asked about (\"needs_confirmation\").")] = False,
) -> dict[str, Any]:
    """Write a single letter into one square of an entry.

    Use for "the third letter is A", or for a rebus square that holds several letters.
    Like crossword_enter_answer, it may ask first before changing a crossing letter.
    """
    return game().set_letter(position, letter, clue, overwrite)


@mcp.tool(name="crossword_erase", title="Erase an entry or a letter", annotations=ERASE)
@voiced
async def crossword_erase(
    ctx: Context,
    clue: ClueRef = None,
    position: Annotated[int | None, Field(
        description="Erase only this letter position (from 1). Leave out to erase the entry.", ge=1, le=60)] = None,
    keep_crossing_letters: Annotated[bool, Field(
        description="When erasing a whole entry, true (default) keeps letters that belong to a "
                    "completely filled crossing entry; false clears every square.")] = True,
) -> dict[str, Any]:
    """Erase an entry, or one letter of it."""
    return game().erase(clue, position, keep_crossing_letters)


@mcp.tool(name="crossword_check", title="Check answers", annotations=WRITE)
@voiced
async def crossword_check(
    ctx: Context,
    scope: Annotated[Literal["clue", "puzzle"], Field(
        description="'clue' checks one entry; 'puzzle' checks everything entered so far.")] = "clue",
    clue: ClueRef = None,
    erase_wrong: Annotated[bool, Field(
        description="True also erases the wrong letters. Only when the player asks for that.")] = False,
) -> dict[str, Any]:
    """Tell the player which entered letters are wrong, without revealing the right ones.

    Returns wrong letter positions for a clue, or the entries containing mistakes for
    the whole puzzle. Unavailable for the rare puzzle file that has no solution in it.
    """
    return game().check(scope, clue, erase_wrong)


@mcp.tool(name="crossword_reveal", title="Reveal a letter, an answer, or the solution", annotations=WRITE)
@voiced
async def crossword_reveal(
    ctx: Context,
    scope: Annotated[Literal["letter", "clue", "puzzle"], Field(
        description="'letter' reveals one square; 'clue' reveals a whole answer; 'puzzle' fills in the "
                    "entire solution (confirm with the player first).")] = "letter",
    clue: ClueRef = None,
    position: Annotated[int | None, Field(
        description="For scope 'letter': which position (from 1). Leave out to reveal the first square "
                    "that is empty or wrong.", ge=1, le=60)] = None,
    confirm: Annotated[bool, Field(
        description="For scope 'clue' or 'puzzle': pass true only after the player has confirmed they "
                    "want that much revealed, if a previous result asked (\"needs_confirmation\").")] = False,
) -> dict[str, Any]:
    """Fill in the correct letters and say them. Only call when the player asks for a reveal.

    This is the only tool that exposes the solution. For scope 'clue' the result
    includes `entry`, the answer as a word, so it can be pronounced as well as spelled.
    Depending on how the server is set up, a whole-answer or full-solution reveal may
    return "needs_confirmation" (ask the player, then call again with confirm true) or
    may be refused, leaving single letters only.
    """
    return game().reveal(scope, clue, position, confirm)


@mcp.tool(name="crossword_set_options", title="Change how the game talks", annotations=WRITE)
@voiced
async def crossword_set_options(
    ctx: Context,
    auto_check: Annotated[bool | None, Field(
        description="True: after each answer, say immediately whether it is correct.")] = None,
    phonetic_spelling: Annotated[bool | None, Field(
        description="True: spell letters as Alfa, Bravo, Charlie, which is easier to tell apart by ear "
                    "than B, D, P, T.")] = None,
) -> dict[str, Any]:
    """Turn check-as-you-go and phonetic-alphabet spelling on or off for this puzzle.

    Call with no arguments to hear the current settings.
    """
    return game().set_options(auto_check, phonetic_spelling)


@mcp.prompt(name="host_a_crossword", title="Host a crossword by voice",
            description="Instructions for a voice agent hosting a crossword for a blind or low-vision player.")
def host_a_crossword() -> str:
    return HOST_GUIDE


# -------------------------------------------------------------------- HTTP and CLI

MIN_TOKEN_LENGTH = 20


def load_tokens(spec: str | None) -> dict[str, str]:
    """Parse VOICE_CROSSWORD_TOKENS, e.g. 'margaret=<long secret>,tester=<another>'.

    Returns {secret: player name}. Each secret is both a password and the key to that
    player's saved games.
    """
    tokens: dict[str, str] = {}
    for part in (spec or "").split(","):
        if not part.strip():
            continue
        name, _, secret = part.strip().partition("=")
        name, secret = name.strip().lower(), secret.strip()
        if not re.fullmatch(r"[a-z0-9][a-z0-9\-]{0,39}", name) or name == "default":
            raise SystemExit(f"Bad player name {name!r} in VOICE_CROSSWORD_TOKENS: use letters, digits and hyphens.")
        if len(secret) < MIN_TOKEN_LENGTH or not re.fullmatch(r"[A-Za-z0-9_\-]+", secret):
            raise SystemExit(f"The token for {name!r} must be at least {MIN_TOKEN_LENGTH} letters, digits, "
                             "hyphens or underscores. Make one with: voice-crossword-mcp --make-token")
        if secret in tokens:
            raise SystemExit("Two players share the same token in VOICE_CROSSWORD_TOKENS.")
        tokens[secret] = name
    return tokens


class PlayerGate:
    """ASGI wrapper that decides which player an HTTP request belongs to.

    A request proves who it is with its token, sent either as ``Authorization: Bearer
    <token>`` or as the last part of the URL (``/mcp/<token>``) for assistants that can
    only be given a URL. The player's name is passed to the tools in an internal header;
    any copy of that header sent by a client is discarded. With no tokens configured
    (local use) every request is the single player "default".
    """

    def __init__(self, app: Any, tokens: dict[str, str], mcp_path: str) -> None:
        self.app, self.tokens, self.mcp_path = app, tokens, mcp_path.rstrip("/") or "/mcp"

    def _player_for(self, secret: str | None) -> str | None:
        found = None
        for known, name in self.tokens.items():  # check every token, in constant time each
            if secret and hmac.compare_digest(known.encode(), secret.encode()):
                found = name
        return found

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = [(k, v) for k, v in scope["headers"] if k.lower() != PLAYER_HEADER.encode()]
        path = scope["path"]
        if path == self.mcp_path or path.startswith(self.mcp_path + "/"):
            player = "default"
            if self.tokens:
                secret = path[len(self.mcp_path) + 1:].strip("/") or None
                if secret is None:
                    auth = next((v.decode("latin-1") for k, v in headers if k.lower() == b"authorization"), "")
                    scheme, _, value = auth.partition(" ")
                    secret = value.strip() if scheme.lower() == "bearer" else None
                found = self._player_for(secret)
                if found is None:
                    body = json.dumps({"error": "unauthorized", "message": "A valid access token is required."}).encode()
                    await send({"type": "http.response.start", "status": 401, "headers": [
                        (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                        (b"www-authenticate", b"Bearer")]})
                    await send({"type": "http.response.body", "body": body})
                    return
                player = found
            headers.append((PLAYER_HEADER.encode(), player.encode()))
            scope = {**scope, "path": self.mcp_path, "raw_path": self.mcp_path.encode(), "headers": headers}
        else:
            scope = {**scope, "headers": headers}
        await self.app(scope, receive, send)


@mcp.custom_route("/health", methods=["GET"])
async def health(request: Any) -> Any:  # noqa: ARG001
    from starlette.responses import JSONResponse
    return JSONResponse({"status": "ok", "server": "voice_crossword_mcp"})


def build_http_app(tokens: dict[str, str], path: str = "/mcp", public_hosts: list[str] | None = None,
                   origins: list[str] | None = None) -> Any:
    """The ASGI app for --http mode: the MCP endpoint behind the player gate."""
    if tokens:
        # A public deployment sits behind a proxy whose hostname we can't know; the token is the lock.
        security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    else:
        hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
        for name in public_hosts or []:
            hosts += [name, f"{name}:*"]
        security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=hosts,
            allowed_origins=["http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*", *(origins or [])])
    inner = mcp.streamable_http_app(streamable_http_path=path, stateless_http=True, json_response=True,
                                    transport_security=security)
    return PlayerGate(inner, tokens, path)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="voice-crossword-mcp",
        description="MCP server for solving Crossword Nexus puzzles by voice.",
        epilog="For a server on the internet, set VOICE_CROSSWORD_TOKENS='name=token,...' so that only "
               "people holding a token can play, each with their own saved games.")
    parser.add_argument("--http", action="store_true",
                        help="serve Streamable HTTP instead of stdio (for assistants that connect over the network)")
    parser.add_argument("--host", default="127.0.0.1", help="address to bind in --http mode (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT") or 8000),
                        help="port in --http mode (default $PORT, else 8000)")
    parser.add_argument("--path", default="/mcp", help="URL path of the MCP endpoint (default /mcp)")
    parser.add_argument("--public-host", action="append", default=[], metavar="HOSTNAME",
                        help="without tokens: a public hostname allowed to forward to this server (repeatable)")
    parser.add_argument("--allow-origin", action="append", default=[], metavar="ORIGIN",
                        help="without tokens: a browser Origin allowed to call the server (repeatable)")
    parser.add_argument("--make-token", action="store_true", help="print a new random access token and exit")
    parser.add_argument("--overwrite", choices=OVERWRITE_MODES, default=None,
                        help="when an entry would change a crossing letter: 'announce' writes it and says so "
                             "(default), 'ask' writes nothing until the player agrees "
                             "(or set VOICE_CROSSWORD_OVERWRITE)")
    parser.add_argument("--reveals", choices=REVEAL_MODES, default=None,
                        help="'prompt' leaves whole-answer reveals to the host prompt (default), 'confirm' makes "
                             "the server require a confirmation, 'letters' allows single letters only "
                             "(or set VOICE_CROSSWORD_REVEALS)")
    args = parser.parse_args()

    global POLICY
    POLICY = Policy(overwrite=args.overwrite or POLICY.overwrite, reveals=args.reveals or POLICY.reveals)

    if args.make_token:
        print(secrets.token_urlsafe(24))
        return
    if not args.http:
        mcp.run("stdio")
        return

    import uvicorn

    tokens = load_tokens(os.environ.get("VOICE_CROSSWORD_TOKENS"))
    local = args.host in ("127.0.0.1", "localhost", "::1")
    if not tokens and (not local or args.public_host):
        raise SystemExit(
            "Refusing to serve beyond this computer without access tokens: anyone who found the address "
            "could play and overwrite the saved games.\nSet VOICE_CROSSWORD_TOKENS='name=token' "
            "(make a token with: voice-crossword-mcp --make-token).")
    app = build_http_app(tokens, args.path, args.public_host, args.allow_origin)
    uvicorn.run(app, host=args.host, port=args.port, log_level="info", access_log=False)


if __name__ == "__main__":
    main()
