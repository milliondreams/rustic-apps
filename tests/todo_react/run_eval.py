"""Score Todo Guild variants against a live model.

Each run boots a fresh guild, seeds the default board, sends one scenario's message and judges the
board afterwards plus what reached the chat. Example, with Studio's llama-server:

    uv run --no-project --with-editable ../rustic-ai/core --with-editable ../rustic-ai/llm-agent \\
        python tests/todo_react/run_eval.py --url http://127.0.0.1:55262/v1 \\
        --model rustic/gemma-4-e2b-it --reps 3
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta
import json
import logging
from pathlib import Path
import re
import sys
import time
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness import VARIANTS, WRITE_TOOLS, Live, Session, Turn, default_board, variant_spec  # noqa: E402

FIELDS = ("todo", "status", "start_time", "deadline")
# Asking the user for an id, as opposed to mentioning one ("Team meeting prep (task_e5)").
ASKS_FOR_ID = re.compile(r"(provide|give|tell me|share|what is|which|know)\b[^.?!]{0,40}\bids?\b", re.IGNORECASE)


def _day(value: str | None) -> date | None:
    return datetime.fromisoformat(value).date() if value else None


def _changed(before: dict, after: dict) -> bool:
    return any(before.get(f) != after.get(f) for f in FIELDS)


def judge(turn: Turn, expect: dict[str, Any]) -> dict[str, Any]:
    """Score one turn. ``passed`` needs every expected effect and no other change to the board."""
    before, after = turn.board_before, turn.board_after
    problems: list[str] = []
    expected_ids = set(expect.get("changed", {})) | set(expect.get("deleted", []))

    for task_id, want in expect.get("changed", {}).items():
        task = after.get(task_id)
        if task is None:
            problems.append(f"{task_id} missing")
            continue
        old = before[task_id]
        if "status" in want and task["status"] != want["status"]:
            problems.append(f"{task_id} status {task['status']}")
        if "todo" in want and task["todo"].strip().lower() != want["todo"]:
            problems.append(f"{task_id} todo {task['todo']!r}")
        if "todo" not in want and task["todo"] != old["todo"]:
            problems.append(f"{task_id} renamed to {task['todo']!r}")
        if "deadline_weekday" in want:
            day = _day(task.get("deadline"))
            if not day or day.weekday() != want["deadline_weekday"] or day < date.today():
                problems.append(f"{task_id} deadline {task.get('deadline')}")
        for field in ("start_time", "deadline"):
            # "<field>_shift_days": that time moves by N days, to the same time of day.
            days = want.get(f"{field}_shift_days")
            if days is not None:
                was, now = old.get(field), task.get(field)
                if (
                    not was
                    or not now
                    or datetime.fromisoformat(now) - datetime.fromisoformat(was) != timedelta(days=days)
                ):
                    problems.append(f"{task_id} {field} {was} -> {now}, not moved {days} days")
        if "start_time_weekday" in want:
            problems += [
                p.replace("added", task_id)
                for p in _check_added(task, {"start_time_weekday": want["start_time_weekday"]}, turn.started)
            ]
        if want.get("deadline_unchanged") and task.get("deadline") != old.get("deadline"):
            problems.append(f"{task_id} deadline set to {task.get('deadline')}")
    for task_id in expect.get("deleted", []):
        if task_id in after:
            problems.append(f"{task_id} not deleted")
    added = [t for t_id, t in after.items() if t_id not in before]
    for want in expect.get("added", []):
        match = [t for t in added if want["todo_has"] in t["todo"].lower()]
        if len(match) != 1:
            problems.append(f"{len(match)} tasks added for {want['todo_has']!r}")
        else:
            problems += _check_added(match[0], want, turn.started)

    wrong = [
        t_id
        for t_id, task in before.items()
        if t_id not in expected_ids and (t_id not in after or _changed(task, after[t_id]))
    ]
    if len(added) > len(expect.get("added", [])):
        wrong.append(f"{len(added) - len(expect.get('added', []))} extra added")
    if wrong:
        problems.append("wrong change: " + ", ".join(wrong))

    # What reached the chat: the orchestrator's answers and the Todo Agent's confirmations of changes.
    replies = " ".join(turn.replies + turn.confirmations).lower()
    if expect.get("reply") or expect.get("reply_has"):
        if not replies:
            problems.append("no reply")
        for needle in expect.get("reply_has", []):
            if needle not in replies:
                problems.append(f"reply lacks {needle!r}")
    if expect.get("asks") and not ("?" in replies or re.search(r"\b(which|specify|clarify)\b", replies)):
        problems.append("did not ask")
    if expect.get("no_id_ask", expect.get("asks")):
        if ASKS_FOR_ID.search(" ".join(turn.replies)):
            problems.append("asked for an id")

    writes = [(n, json.dumps(a, sort_keys=True)) for n, a in turn.tool_calls if n in WRITE_TOOLS]
    return {
        "passed": not problems,
        "problems": problems,
        "wrong_change": bool(wrong),
        "repeated_write": len(writes) != len(set(writes)),
        "asked_for_id": bool(ASKS_FOR_ID.search(" ".join(turn.replies))),
        "replied": bool(replies),
        "extra_replies": len(turn.replies) > 1,
        "model_calls": len(turn.model_calls),
        "tool_calls": [[n, a] for n, a in turn.tool_calls],
        "replies": turn.replies,
        "confirmations": turn.confirmations,
        "seconds": round(turn.seconds, 1),
        "timed_out": turn.timed_out,
    }


def _check_added(task: dict, want: dict, started: datetime) -> list[str]:
    """Check an added task's times. Offsets count days from the day the turn started."""
    problems = []
    for field in ("start_time", "deadline"):
        value = task.get(field)
        at = datetime.fromisoformat(value) if value else None
        if f"{field}_weekday" in want and (
            not at or at.weekday() != want[f"{field}_weekday"] or at.date() < started.date()
        ):
            problems.append(f"added {field} {value}")
        if f"{field}_offset_days" in want and (
            not at or (at.date() - started.date()).days != want[f"{field}_offset_days"]
        ):
            problems.append(f"added {field} {value}")
        if f"{field}_hour" in want and (not at or at.hour != want[f"{field}_hour"]):
            problems.append(f"added {field} {value} not at {want[f'{field}_hour']}:00")
    if want.get("no_deadline") and task.get("deadline"):
        problems.append(f"added deadline {task['deadline']}")
    if want.get("start_now") and abs(datetime.fromisoformat(task["start_time"]) - started) > timedelta(minutes=5):
        problems.append(f"added start_time {task['start_time']}")
    return problems


def _changed_any(before: dict, after: dict) -> bool:
    return set(before) != set(after) or any(_changed(before[k], after[k]) for k in before)


def summarize(results: list[dict]) -> str:
    by_variant: dict[str, list[dict]] = defaultdict(list)
    for r in results:
        by_variant[r["variant"]].append(r)
    lines = [
        "| Variant | Passed | Wrong change | Repeated write | Asked for id | Replied | More than one reply "
        "| Model calls (avg) | Seconds (avg) |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for variant, rows in by_variant.items():
        n = len(rows)

        def count(key):
            return sum(1 for r in rows if r[key])

        lines.append(
            f"| {variant} | {count('passed')}/{n} | {count('wrong_change')} | {count('repeated_write')} | "
            f"{count('asked_for_id')} | {count('replied')}/{n} | {count('extra_replies')} | "
            f"{sum(r['model_calls'] for r in rows) / n:.1f} | "
            f"{sum(r['seconds'] for r in rows) / n:.1f} |"
        )
    scenarios = sorted({r["scenario"] for r in results}, key=[r["scenario"] for r in results].index)
    lines += ["", "| Scenario | " + " | ".join(by_variant) + " |", "|---|" + "---|" * len(by_variant)]
    for s in scenarios:
        cells = []
        for variant in by_variant:
            rows = [r for r in by_variant[variant] if r["scenario"] == s]
            cells.append(f"{sum(r['passed'] for r in rows)}/{len(rows)}")
        lines.append(f"| {s} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default="http://127.0.0.1:55262/v1", help="OpenAI-compatible base URL")
    parser.add_argument("--model", default="rustic/gemma-4-e2b-it")
    parser.add_argument("--variants", default=",".join(VARIANTS))
    parser.add_argument("--scenarios", default="", help="comma-separated scenario ids; default all")
    parser.add_argument("--reps", type=int, default=2)
    parser.add_argument("--max-round-trips", type=int, default=6)
    parser.add_argument("--out", default="", help="directory for results.json and summary.md")
    args = parser.parse_args()
    logging.disable(logging.WARNING)

    spec_file = Path(__file__).resolve().parent / "scenarios.json"
    scenarios = json.loads(spec_file.read_text())["scenarios"]
    if args.scenarios:
        wanted = args.scenarios.split(",")
        scenarios = [s for s in scenarios if s["id"] in wanted]
    variants = args.variants.split(",")
    backend = Live(args.url, args.model)
    out = Path(args.out or f"todo-react-eval-{time.strftime('%Y%m%d-%H%M%S')}")
    out.mkdir(parents=True, exist_ok=True)

    results = []
    total = len(variants) * len(scenarios) * args.reps
    for rep in range(args.reps):
        for variant in variants:
            spec = variant_spec(variant, max_round_trips=args.max_round_trips)
            for scenario in scenarios:
                with Session(spec) as session:
                    session.seed(default_board())
                    turn = session.turn(scenario["say"], backend)
                row = {"variant": variant, "scenario": scenario["id"], "rep": rep} | judge(turn, scenario["expect"])
                results.append(row)
                mark = "PASS" if row["passed"] else "FAIL " + "; ".join(row["problems"])
                calls = " -> ".join(n for n, _ in row["tool_calls"]) or "-"
                print(f"[{len(results)}/{total}] {variant:13} {scenario['id']:13} {mark} | {calls}", flush=True)
                (out / "results.json").write_text(json.dumps(results, indent=1, default=str))

    summary = summarize(results)
    (out / "summary.md").write_text(
        f"Model: {args.model}\nReps: {args.reps}, max round trips: {args.max_round_trips}\n\n{summary}\n"
    )
    print("\n" + summary)
    print(f"\nResults in {out.resolve()}")


if __name__ == "__main__":
    main()
