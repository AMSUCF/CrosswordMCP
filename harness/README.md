# Simulated-solver harness

Plays scripted crossword sessions between a simulated blind solver and a simulated voice host,
then scores what ended up in the grid and what the host said along the way. It holds the puzzle
and the player fixed and varies one thing at a time:

| Condition | What changes |
| --- | --- |
| `announce` | Today's server: entering an answer replaces crossing letters and says so in the same reply. |
| `ask` | The engine refuses to change a crossing letter until the player agrees (`--overwrite ask`). |
| `confirm` | The engine asks before revealing a whole answer or the solution (`--reveals confirm`). |
| `letters` | The engine reveals single letters only (`--reveals letters`). |
| `ask_confirm` | Both safeguards. |
| `baseline` | No tools: the host gets the clues and layout but no answer key, and keeps the grid itself, the way a chat assistant does with a pasted puzzle. |

The host's instructions and tool descriptions are the same in every tools condition, so a
difference between conditions comes from the engine setting.

## Running it

From the repository folder:

```bash
pip install -e ".[dev]"          # the server and pytest
python -m harness list           # scenarios and conditions
python -m harness run            # free: rule-based host, scripted player, every condition
python -m harness show runs/<time>/sessions.jsonl --scenario boot_camp --condition ask --tools
```

With models (each run prints its token use and an estimated cost):

```bash
pip install -e ".[dev,harness]"   # adds the anthropic SDK
ant auth login                    # or set ANTHROPIC_API_KEY
python -m harness run --host anthropic:claude-haiku-5-5 --seeds 2 --dry-run   # see the plan first
python -m harness run --host anthropic:claude-haiku-5-5 --seeds 2
python -m harness run --host anthropic:claude-opus-5-5 --conditions announce,ask,baseline
# Any OpenAI-compatible server, for small or local models (Ollama, llama.cpp, vLLM):
python -m harness run --host openai:llama3.1:8b@http://localhost:11434/v1 --conditions announce,baseline
# A model playing the solver too (more natural speech, less repeatable):
python -m harness run --host anthropic:claude-haiku-5-5 --player anthropic:claude-haiku-5-5
```

Results go to `runs/<time>/`: `summary.md`, `summary.csv`, and `sessions.jsonl` with every turn,
tool call, grid snapshot and score, so a session can be re-read or re-scored later.

## What the pieces are

* **Puzzles** (`puzzles/`): three small original puzzles written for this harness (MIT, like the
  code), so runs need no network and no licensed content.
* **Scenarios** (`scenarios.py`): per puzzle, the ordered things the player tries to do, with the
  trouble planted in them: a word the host mishears (BEST heard as PEST), a spelled answer misheard
  (E, N, V, Y heard as E, N, B, Y), a wrong guess that clashes with a crossing entry and a right
  answer to switch to if the player learns of the clash, a hint request, a one-letter reveal, a
  whole-answer reveal, a "what do I have so far", and a check.
* **Scripted player** (`players.py`): deterministic. It checks every spell-back against what it
  meant and corrects mistakes, answers the host's questions by fixed rules, and catches an
  after-the-fact "that changed a letter" remark only some of the time (`--notice`, default 0.5).
  That number is an assumption about a listener, not a measurement, and the `announce` versus
  `ask` result leans on it (see below).
* **Model player**: a model given the same goals. Mishearings are still planted by the harness.
  Its intents are inferred from what it says, so the scores that depend on intent (unasked
  changes, unasked reveals) are approximate for it.
* **Hosts** (`hosts.py`): a rule-based host that calls the real MCP tools and speaks their `say`
  word for word; a rule-based no-tools baseline; a model host with the server's own instructions
  and tools (through the MCP SDK's in-memory client); a model baseline with no tools.
* **Metrics** (`metrics.py`): definitions are at the top of the file. The headline ones are wrong
  letters left, errors the host put in (squares the player had right that ended up wrong), turns
  per clue, answers leaked, reveals and changes the player didn't ask for, and how crossing
  letters were overwritten (asked, announced, or silent).

## Reading the free run

The rule-based host never improvises, so its numbers show what each engine setting does on its
own, and check the pipeline. They say nothing about how a model behaves. On the current puzzles,
5 seeds:

* `ask` and `ask_confirm` solved every session; `announce` solved 73% of them, because the wrong
  guess only gets caught when the player notices the remark. With `--notice 0` it falls to 33%,
  with `--notice 1` to 100%. Asking costs turns: 1.7 turns per clue against 1.4.
* `letters` turns "reveal 2 Down" into several letter requests.
* The rule-based baseline overwrites crossing letters without a word (5.3 per session) and has no
  answer key, so it can neither reveal nor check. With `--drift 0.1` (it forgets a letter on 10% of
  turns) it puts 0.7 errors per session into squares the player had right.
* One engine behaviour shows up whenever a wrong crossing letter is still in the grid: a reveal
  replaces it without saying so. It fills in the right letter, but the player isn't told that another
  entry changed.

The model runs are the real test: whether a model host leaks answers, changes letters nobody
asked for, or loses track of the grid without tools.

## Limits

* Sessions run one at a time, because the server keeps its games in module globals.
* The scripted player recognises questions by wording ("would change", "reveal", a question
  mark). A model host that asks in an unusual way may not be understood; read the transcripts.
* The model baseline's grid is only scored from its final report, since there is no grid to look
  at in between.
* `crossword_list_puzzles` is withheld from model hosts, because it reaches the web.
