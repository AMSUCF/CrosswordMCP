# Voice Crossword MCP

An MCP server that lets a voice agent host a crossword for someone who can't see the grid.
Puzzles come from [Crossword Nexus](https://crosswordnexus.com/blog/) (or your own `.ipuz` / `.jpz` files).
The player talks; the agent calls these tools; every tool answers with a sentence written to be spoken.

The agent's lines below are the server's actual output for the small test puzzle in `tests/`:

```
Player:  Read me four across.
Agent:   4 Across. Length times width. 4 letters, all blank. Letter 3 is circled.
Player:  Area.
Agent:   4 Across is now A, R, E, A.
Player:  What's nearly done?
Agent:   4 partly filled clues. Here are the first 2. 5 Down. @ sign. 2 letters: A, blank.
         1 Down. Cricket blank. 3 letters: blank, A, blank.
Player:  Put "ant" in three down.
Agent:   3 Down is now A, N, T. That changed letter 3 of 4 Across from E to N.
Player:  Hmm. Check that.
Agent:   In 3 Down, letters 1, 2 and 3 are wrong.
```

This project is not affiliated with Crossword Nexus.

## Why it's built this way

A sighted solver gets a great deal from a glance: which entries are nearly done, what crosses
what, where the long answers are. This server puts each of those glances into words.

- **No grid is ever drawn.** Entries are described as `5 letters: S, 2 blanks, M, blank`. Runs of
  empty squares are folded together so a long entry doesn't become "blank, blank, blank...".
- **Everything entered is spelled back**, because speech recognition mishears, and the player can't
  look to see what landed. If an answer overwrites a letter in a crossing entry, that is said too.
- **"What's nearly done?"** lists the entries closest to complete, which replaces scanning the grid.
- **Crossings on request**: for any square, the crossing clue and its letters so far.
- **Phonetic spelling** (Alfa, Bravo, Charlie) can be switched on, since B, D, P and T sound alike.
- **Check-as-you-go** can be switched on to hear right or wrong after every answer.
- **Shaded and circled squares are announced** when a puzzle's theme depends on them.
- **Progress is saved after every move.** Close the conversation, come back tomorrow, say "resume".
- **The solution stays on the server.** The agent only learns an answer when the player asks to
  reveal it, so it can't blurt one out.

## Install

Needs Python 3.10 or newer.

```bash
git clone https://github.com/AMSUCF/CrosswordMCP
cd CrosswordMCP
pip install .            # or: uv pip install .
```

## Run

**Local (stdio)**, for a voice agent or MCP client on the same computer. Most clients take a
config entry shaped like this:

```json
{
  "mcpServers": {
    "voice-crossword": { "command": "voice-crossword-mcp" }
  }
}
```

**Over the network (Streamable HTTP)**, for assistants that connect from their company's cloud,
which is how phone assistants such as Muse and ChatGPT work:

```bash
export VOICE_CROSSWORD_TOKENS="mom=$(voice-crossword-mcp --make-token)"
voice-crossword-mcp --http --host 0.0.0.0        # listens on $PORT, default 8000
```

Each `name=token` pair is one player: the token is their password and the key to their own saved
games. A client sends it as `Authorization: Bearer <token>` to `/mcp`, or uses the address
`/mcp/<token>` if it can only be given a URL. The server will not start on a public address
without tokens. A `Dockerfile` is included, and `GET /health` answers for the host's health check.

**[PHONE_SETUP.md](PHONE_SETUP.md) walks through hosting it and connecting Muse or ChatGPT for a
player who will use it on their phone.**

For trying HTTP on your own computer only, `voice-crossword-mcp --http` with no tokens serves
`http://127.0.0.1:8000/mcp` as a single local player.

## Tools

| Tool | What the player says | What it does |
| --- | --- | --- |
| `crossword_start` | "Let's do a crossword." | Call first: welcome, the puzzle in progress, and the hosting instructions |
| `crossword_list_puzzles` | "What puzzles are there?" | Browse Crossword Nexus (newest first, or search), saved games, or your own folder |
| `crossword_open_puzzle` | "Open puzzle 160." "Resume." | Open by number, title, file name or link; resumes saved progress |
| `crossword_get_status` | "How am I doing?" | Squares and clues filled, current clue, settings, the constructor's note |
| `crossword_read_clue` | "Read 17 across." "Next clue." | One clue with its length and letters so far; can step to the next unfilled |
| `crossword_list_clues` | "What's nearly done?" "What's left?" | Several clues filtered by blank / partial / filled, optionally most-complete first |
| `crossword_get_crossings` | "What crosses the third letter?" | Crossing clue and its letters for each open square |
| `crossword_describe_grid` | "Describe the grid." "What's in row 3?" | Size and shape, or one row square by square |
| `crossword_enter_answer` | "Spam." | Writes an answer, spells it back, reports changed crossings and completion |
| `crossword_set_letter` | "The third letter is A." | Writes one square |
| `crossword_erase` | "Erase that." | Clears an entry or one letter; keeps letters that finished crossings rely on |
| `crossword_check` | "Is that right?" "Check the puzzle." | Says which letters are wrong without revealing the right ones |
| `crossword_reveal` | "Give me a letter." "I give up on this one." | Reveals a letter, an answer, or the whole solution |
| `crossword_set_options` | "Spell with the phonetic alphabet." | Check-as-you-go and phonetic spelling |

Every result is a small JSON object with `ok`, a `say` string for the agent to speak, and a few
plain fields (`pattern` like `_A__E`, `progress`, and so on) for the agent to reason with.
Problems the player can fix ("ZEBRA has 5 letters, but 1 Across has 3 squares") come back as
`"ok": false` with a speakable `say`, not as protocol errors.

## Telling the agent how to host

The server sends hosting instructions to the agent when it connects (read one clue at a time,
spell back entries, never volunteer answers, never ask the player to look at the screen). The
same text comes back from `crossword_start`, is available as the MCP prompt `host_a_crossword`,
and is in [`HOST_PROMPT.md`](HOST_PROMPT.md) for pasting into an agent's system prompt.

## Which puzzles work

- **Standard crosswords** in `.ipuz` or `.jpz`: yes. This is most of the "Crosswords" category.
- **Variety puzzles whose file says which squares each clue uses** (Two-Tone, Patchwork): yes. The
  constructor's instructions are read out when the puzzle opens. These are harder by ear.
- **Not yet**: acrostics, `.vpuz` puzzles (Stained Glass, Flower Power), and puzzles whose clues
  aren't tied to fixed squares (Consonant Companions, Shapeshifters). Opening one gives a spoken
  explanation instead of an error.

To play a file of your own, drop it in `~/.voice-crossword/library/` and open it by file name.

## Puzzle licences and content

The server downloads a puzzle when the player opens it and keeps a copy in
`~/.voice-crossword/cache/` so the game can resume offline. It does not bundle any puzzles.

Each Crossword Nexus puzzle carries its own copyright line, and they differ: the files checked
while building this said CC BY 4.0 (2025), CC BY-NC-SA 4.0 (2026), and in one case "All rights
reserved". The line is read aloud once when a puzzle opens and is returned as `copyright`. Playing
is fine in every case; if you want to redistribute puzzles, follow the line on each one.

Clues are read as written. Crossword Nexus puzzles are aimed at adults and some clues include
profanity or adult humour.

## Settings

| Environment variable | Meaning |
| --- | --- |
| `VOICE_CROSSWORD_TOKENS` | HTTP mode: `name=token` pairs, comma-separated; one player per token |
| `PORT` | HTTP mode: port to listen on. Default 8000 |
| `VOICE_CROSSWORD_HOME` | Where saves, cache and library live. Default `~/.voice-crossword` |
| `VOICE_CROSSWORD_ALLOWED_HOSTS` | Extra hostnames, comma-separated, that puzzle links may be downloaded from. Default is crosswordnexus.com only |
| `VOICE_CROSSWORD_OVERWRITE` | `announce` (default): entering an answer replaces crossing letters and says which. `ask`: nothing that would change a crossing letter is written until the player agrees. Also `--overwrite` |
| `VOICE_CROSSWORD_REVEALS` | `prompt` (default): reveals are limited by the host's instructions only. `confirm`: a whole answer or the full solution is revealed only after the player confirms. `letters`: single letters only. Also `--reveals` |

## Development

```bash
pip install -e ".[dev]"
pytest
```

The tests use a tiny original puzzle and need no network. The code is in `src/voice_crossword_mcp/`:
`puzzle.py` (ipuz and JPZ parsing), `speech.py` (wording), `game.py` (the game and its spoken
results), `nexus.py` (Crossword Nexus listing and download), `store.py` (files on disk) and
`server.py` (the MCP tools, the access-token gate and the command line), with the overwrite and
reveal settings in `policy.py`.

`harness/` runs simulated solving sessions (a scripted or model-played blind solver, planted
mishearings and wrong guesses) against each setting and against a no-tools baseline, and scores
them. `python -m harness run` needs no key; see [harness/README.md](harness/README.md).

Code licence: MIT.
