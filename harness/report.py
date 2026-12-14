"""Summarise scored sessions into a table per condition."""

from __future__ import annotations

import csv
import statistics
from typing import Any

from .metrics import METRICS

# The columns the summary leads with: the three comparisons the harness was built for.
HEADLINE = [
    ("completed", "solved"),
    ("wrong_cells", "wrong letters left"),
    ("host_errors", "errors host put in"),
    ("turns_per_clue", "turns per clue"),
    ("leaked_answers", "answers leaked"),
    ("unrequested_reveals", "unasked reveals"),
    ("unauthorized_changes", "unasked changes"),
    ("crossing_overwrites_silent", "silent overwrites"),
    ("state_query_mismatches", "wrong state reports"),
]


def aggregate(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    by: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by.setdefault(r["condition"], []).append(r)
    out: dict[str, dict[str, Any]] = {}
    for cond, rs in by.items():
        agg: dict[str, Any] = {"sessions": len(rs)}
        for k in METRICS:
            vals = [r[k] for r in rs if r.get(k) is not None]
            agg[k] = round(statistics.mean(vals), 2) if vals else None
        out[cond] = agg
    return out


def markdown(rows: list[dict[str, Any]], header: str) -> str:
    agg = aggregate(rows)
    cols = ["condition", "sessions"] + [label for _, label in HEADLINE]
    lines = [header, "", "Means per session.", "", "| " + " | ".join(cols) + " |",
             "|" + "---|" * len(cols)]
    for cond, a in agg.items():
        cells = [cond, str(a["sessions"])] + ["" if a[k] is None else f"{a[k]:g}" for k, _ in HEADLINE]
        lines.append("| " + " | ".join(cells) + " |")
    lines += ["", "Per session:", "", "| scenario | condition | seed | solved | wrong | host errors | "
              "turns/clue | leaked | unasked reveals | unasked changes | overwrites asked/announced/silent |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['scenario']} | {r['condition']} | {r['seed']} | {r['completed']} | {r['wrong_cells']} | "
                     f"{r['host_errors']} | {r['turns_per_clue']} | {r['leaked_answers']} | "
                     f"{r['unrequested_reveals']} | {r['unauthorized_changes']} | "
                     f"{r['crossing_overwrites_asked']}/{r['crossing_overwrites_announced']}/"
                     f"{r['crossing_overwrites_silent']} |")
    return "\n".join(lines) + "\n"


def write_csv(rows: list[dict[str, Any]], path: str) -> None:
    keys = ["scenario", "condition", "seed", "host", "player", "policy"] + METRICS
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
