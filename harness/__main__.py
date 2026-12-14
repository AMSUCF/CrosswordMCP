"""Command line: python -m harness run ... | python -m harness list

Examples:
  python -m harness run                              # free: mock host, scripted player, every condition
  python -m harness run --host anthropic:claude-haiku-5-5 --seeds 2 --conditions announce,ask
  python -m harness run --host openai:llama3.1:8b@http://localhost:11434/v1 --conditions announce,baseline
  python -m harness run --host anthropic:claude-opus-5-5 --dry-run   # show the plan, call nothing
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import sys

from .metrics import score
from .models import load_model
from .report import markdown, write_csv
from .scenarios import SCENARIOS
from .session import CONDITIONS, Session


def _split(value: str, allowed: dict) -> list[str]:
    names = list(allowed) if value == "all" else [v.strip() for v in value.split(",") if v.strip()]
    bad = [n for n in names if n not in allowed]
    if bad:
        raise SystemExit(f"Unknown: {', '.join(bad)}. Choose from: {', '.join(allowed)}")
    return names


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="python -m harness", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="list scenarios and conditions")
    sh = sub.add_parser("show", help="print one recorded session as a readable transcript")
    sh.add_argument("sessions", help="a sessions.jsonl file from a run")
    sh.add_argument("--scenario")
    sh.add_argument("--condition")
    sh.add_argument("--seed", type=int)
    sh.add_argument("--tools", action="store_true", help="include tool calls and results")
    r = sub.add_parser("run", help="run simulated sessions")
    r.add_argument("--host", default="mock",
                   help="mock (free, rule-based), anthropic:MODEL, or openai:MODEL@BASE_URL")
    r.add_argument("--player", default="scripted",
                   help="scripted (default), anthropic:MODEL, or openai:MODEL@BASE_URL; a model player needs a model host")
    r.add_argument("--conditions", default="all", help=f"comma list or all: {', '.join(CONDITIONS)}")
    r.add_argument("--scenarios", default="all", help=f"comma list or all: {', '.join(SCENARIOS)}")
    r.add_argument("--seeds", type=int, default=3, help="sessions per scenario and condition")
    r.add_argument("--notice", type=float, default=0.5,
                   help="chance the scripted player catches a 'that changed a letter' remark (an assumption)")
    r.add_argument("--drift", type=float, default=0.0,
                   help="mock baseline only: chance per turn that it forgets a letter")
    r.add_argument("--max-turns", type=int, default=60)
    r.add_argument("--effort", default=None, help="Anthropic effort: low, medium, high, xhigh, max")
    r.add_argument("--out", default=None, help="output folder (default runs/<timestamp>)")
    r.add_argument("--dry-run", action="store_true", help="print the plan and stop, with no model calls")
    args = p.parse_args(argv)

    if args.cmd == "list":
        for name, sc in SCENARIOS.items():
            print(f"scenario {name}: {sc['puzzle']}, {len(sc['goals'])} goals")
        for name, c in CONDITIONS.items():
            print(f"condition {name}: {c.about}")
        return

    if args.cmd == "show":
        show(args)
        return

    conditions = _split(args.conditions, CONDITIONS)
    scenarios = _split(args.scenarios, SCENARIOS)
    if args.host == "mock" and args.player != "scripted":
        raise SystemExit("The mock host only understands the scripted player. Use a model host with a model player.")
    plan = [(s, c, seed) for c in conditions for s in scenarios for seed in range(args.seeds)]
    print(f"{len(plan)} sessions: host {args.host}, player {args.player}, conditions {', '.join(conditions)}, "
          f"scenarios {', '.join(scenarios)}, {args.seeds} seed(s) each.")
    if args.dry_run:
        if args.host != "mock" or args.player != "scripted":
            # A scripted session takes about 15 to 25 player turns; each host turn is one or a few model calls.
            print("Rough size: 15 to 25 player turns per session, so about "
                  f"{len(plan) * 15} to {len(plan) * 25 * 3} host model calls.")
        print("Dry run: nothing was called.")
        return

    models = {spec: load_model(spec, args.effort) for spec in {args.host, args.player} - {"mock", "scripted"}}
    out = args.out or os.path.join("runs", dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
    os.makedirs(out, exist_ok=True)
    rows = asyncio.run(_run_all(plan, args, models, out))
    header = f"# Harness run: host {args.host}, player {args.player}"
    summary = markdown(rows, header)
    for spec, model in models.items():
        cost = model.usage.cost(model.name)
        summary += (f"\n{spec}: {model.usage.calls} calls, {model.usage.input} input + {model.usage.cache_read} cached "
                    f"+ {model.usage.output} output tokens"
                    + (f", about ${cost:.2f}" if cost is not None else "")
                    + (f", {model.usage.refusals} refusals" if model.usage.refusals else "") + ".\n")
    with open(os.path.join(out, "summary.md"), "w") as f:
        f.write(summary)
    write_csv(rows, os.path.join(out, "summary.csv"))
    print(summary)
    print(f"Transcripts and scores are in {out}/")


def show(args: argparse.Namespace) -> None:
    with open(args.sessions) as f:
        for line in f:
            rec = json.loads(line)
            if ((args.scenario and rec["scenario"] != args.scenario) or (args.condition and rec["condition"] != args.condition)
                    or (args.seed is not None and rec["seed"] != args.seed)):
                continue
            print(f"=== {rec['scenario']} / {rec['condition']} / seed {rec['seed']} ({rec['host']} host, {rec['player']} player)")
            for t in rec["turns"]:
                if "host" not in t:
                    print(f"-- {t.get('note', '')}")
                    continue
                heard = f"   [host heard: {t['heard']}]" if t.get("heard") else ""
                print(f"PLAYER: {t['player']}{heard}")
                if args.tools:
                    for x in t["tools"]:
                        print(f"   tool {x['name']} {json.dumps(x['args'])} -> {x['result'].get('say', x['result'])}")
                print(f"HOST:   {t['host']}")
            print("metrics:", json.dumps(rec["metrics"]))
            print()


async def _run_all(plan: list, args: argparse.Namespace, models: dict, out: str) -> list[dict]:
    rows = []
    with open(os.path.join(out, "sessions.jsonl"), "w") as f:
        for n, (scenario, cond, seed) in enumerate(plan, 1):
            session = Session(scenario, CONDITIONS[cond], seed, args.host, args.player, models,
                              notice=args.notice, max_turns=args.max_turns, drift=args.drift)
            try:
                rec = await session.run()
            except Exception as exc:  # noqa: BLE001 - one broken session shouldn't lose the batch
                print(f"[{n}/{len(plan)}] {scenario} {cond} seed {seed}: failed: {exc}", file=sys.stderr)
                continue
            metrics = score(rec)
            rec["metrics"] = metrics
            f.write(json.dumps(rec) + "\n")
            row = {k: rec[k] for k in ("scenario", "condition", "seed", "host", "player", "policy")} | metrics
            rows.append(row)
            print(f"[{n}/{len(plan)}] {scenario} {cond} seed {seed}: solved={metrics['completed']} "
                  f"wrong={metrics['wrong_cells']} leaked={metrics['leaked_answers']} turns={metrics['player_turns']}")
    return rows


if __name__ == "__main__":
    main()
