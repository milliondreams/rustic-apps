"""Score local models on the calls our apps make.

Each case sends a request the way an app does (its own prompt files, tools, response
formats and limits, read from apps/ at run time) and checks the reply the way the app's
own code or routes would. Agenda runs its existing guild-level eval
(tests/todo_react/run_eval.py) and is folded into the same report.

    python3 tests/model_panel/panel.py --url http://127.0.0.1:8080/v1 \
        --model rustic/gemma-4-e2b-it --model rustic/granite-4.2-3b --reps 3 --agenda

Stdlib only. Results go to --out (results.json, summary.md).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent

# Packages the Agenda eval runs with (as in tests/todo_react/README.md).
AGENDA_WITH = ["rusticai-core==1.5.4", "rusticai-llm-agent==1.5.2"]


class CaseError(Exception):
    """A reply the app would reject: the case fails with this message."""


@dataclass
class Reply:
    body: dict
    seconds: float

    @property
    def choice(self) -> dict:
        choices = self.body.get("choices") or []
        if len(choices) != 1:
            raise CaseError(f"{len(choices)} choices")
        return choices[0]

    @property
    def message(self) -> dict:
        return self.choice.get("message") or {}

    @property
    def content(self) -> str:
        content = self.message.get("content")
        return content if isinstance(content, str) else ""

    @property
    def reasoning(self) -> str:
        return self.message.get("reasoning_content") or ""

    @property
    def finish(self) -> str:
        return self.choice.get("finish_reason") or ""

    @property
    def tool_calls(self) -> list[dict]:
        return self.message.get("tool_calls") or []

    def calls(self) -> list[tuple[str, str, Any]]:
        """(id, name, parsed arguments) for each tool call; unparsable arguments fail."""
        out = []
        for call in self.tool_calls:
            fn = call.get("function") or {}
            raw = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw)
            except json.JSONDecodeError:
                raise CaseError(f"tool call {fn.get('name')} has invalid JSON arguments: {raw[:120]}")
            out.append((call.get("id") or "", fn.get("name") or "", args))
        return out

    def text(self) -> str:
        """A text reply, as the apps accept one: no tool calls, finish 'stop', some content."""
        if self.tool_calls:
            names = ", ".join(c.get("function", {}).get("name", "?") for c in self.tool_calls)
            raise CaseError(f"called {names} instead of replying")
        if not self.content.strip():
            raise CaseError("empty reply" + (" (reasoning only)" if self.reasoning else ""))
        if self.finish != "stop":
            raise CaseError(f"finish_reason {self.finish!r}")
        return self.content


@dataclass
class Run:
    """What one case did: the calls it made and what went wrong."""

    replies: list[Reply] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    retried: bool = False

    @property
    def seconds(self) -> float:
        return sum(r.seconds for r in self.replies)


class Client:
    def __init__(self, url: str, model: str, timeout: float):
        self.url = url.rstrip("/") + "/chat/completions"
        self.model = model
        self.timeout = timeout

    def chat(self, run: Run, request: dict) -> Reply:
        payload = {"model": self.model, **request}
        data = json.dumps(payload).encode()
        req = urllib.request.Request(self.url, data=data, headers={"Content-Type": "application/json"})
        started = time.time()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = json.loads(resp.read())
        except urllib.error.HTTPError as e:
            raise CaseError(f"HTTP {e.code}: {e.read()[:200].decode(errors='replace')}")
        except TimeoutError:
            raise CaseError(f"no reply in {self.timeout:.0f} s")
        reply = Reply(body, time.time() - started)
        run.replies.append(reply)
        return reply


@dataclass
class Case:
    app: str
    agent: str
    id: str
    run: Callable[[Client, Run], None]
    released: bool = True


# ---------------------------------------------------------------- shared checks


def json_schema_format(schema: dict) -> dict:
    """What LiteLLM sends for a bare schema in response_format (strict, no name)."""
    return {"type": "json_schema", "json_schema": {"schema": schema, "strict": True}}


def validate(schema: dict, value: Any, defs: dict | None = None, path: str = "$") -> list[str]:
    """A small JSON Schema check: the keywords our app and tool schemas use."""
    defs = defs if defs is not None else schema.get("$defs", {})
    if "$ref" in schema:
        return validate(defs[schema["$ref"].split("/")[-1]], value, defs, path)
    if "anyOf" in schema:
        options = [validate(s, value, defs, path) for s in schema["anyOf"]]
        return [] if any(not o for o in options) else options[0]
    problems = []
    kind = schema.get("type")
    types = {
        "object": dict, "array": list, "string": str, "boolean": bool,
        "integer": int, "number": (int, float), "null": type(None),
    }
    if kind and not isinstance(value, types[kind]) or (kind in ("integer", "number") and isinstance(value, bool)):
        return [f"{path} is {type(value).__name__}, not {kind}"]
    if "enum" in schema and value not in schema["enum"]:
        problems.append(f"{path} = {value!r} not in {schema['enum']}")
    if isinstance(value, str):
        if len(value) > schema.get("maxLength", 1 << 30):
            problems.append(f"{path} longer than {schema['maxLength']}")
        if len(value) < schema.get("minLength", 0):
            problems.append(f"{path} shorter than {schema['minLength']}")
    if isinstance(value, list):
        if len(value) > schema.get("maxItems", 1 << 30):
            problems.append(f"{path} has more than {schema['maxItems']} items")
        if len(value) < schema.get("minItems", 0):
            problems.append(f"{path} has fewer than {schema['minItems']} items")
        if schema.get("uniqueItems") and len({json.dumps(v, sort_keys=True) for v in value}) != len(value):
            problems.append(f"{path} has repeated items")
        for i, item in enumerate(value):
            problems += validate(schema.get("items", {}), item, defs, f"{path}[{i}]")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                problems.append(f"{path}.{key} missing")
        for key, item in value.items():
            if key in props:
                problems += validate(props[key], item, defs, f"{path}.{key}")
            elif schema.get("additionalProperties") is False:
                problems.append(f"{path}.{key} not allowed")
    return problems


def strict_json(text: str, keys: list[str] | None = None) -> dict:
    """JSON as Scholar's routes accept it: no fences or prose, no raw control characters
    in strings, and (when given) exactly these keys in this order."""
    if "```" in text:
        raise CaseError("JSON wrapped in a code fence")
    try:
        value = json.loads(text.strip())  # strict: rejects raw newlines inside strings
    except json.JSONDecodeError as e:
        raise CaseError(f"not valid JSON ({e.msg})")
    if not isinstance(value, dict):
        raise CaseError("JSON is not an object")
    if keys is not None and list(value) != keys:
        raise CaseError(f"keys {list(value)}, expected {keys} in that order")
    return value


def loose_json(text: str) -> Any:
    """JSON as the fence-stripping $eval routes accept it (Data Desk, Clipper)."""
    match = re.search(r"\{[\s\S]*\}", text)
    raw = match.group(0) if match else text
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise CaseError(f"not valid JSON ({e.msg})")


def sentences(text: str) -> int:
    text = re.sub(r"\d\.\d", "0", text)
    return len([s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()])


def contains(text: str, *needles: str) -> None:
    lower = text.lower()
    missing = [n for n in needles if n.lower() not in lower]
    if missing:
        raise CaseError(f"reply lacks {missing}: {text[:160]!r}")


def lacks(text: str, *needles: str) -> None:
    lower = text.lower()
    found = [n for n in needles if n.lower() in lower]
    if found:
        raise CaseError(f"reply contains {found}: {text[:160]!r}")


# ---------------------------------------------------------------- running


# A case slower than this fails: a reply that takes longer is too slow to use, whatever it says.
MAX_SECONDS = 120


def run_case(client: Client, case: Case) -> dict:
    run = Run()
    problem = ""
    try:
        case.run(client, run)
    except CaseError as e:
        problem = str(e)
    except Exception as e:  # a bug in the case, or an unexpected reply shape
        problem = f"{type(e).__name__}: {e}"
    if not problem and run.seconds > MAX_SECONDS:
        problem = f"took {run.seconds:.0f} s, over {MAX_SECONDS} s"
    return {
        "app": case.app,
        "agent": case.agent,
        "case": case.id,
        "released": case.released,
        "passed": not problem,
        "problem": problem,
        "retried": run.retried,
        "calls": len(run.replies),
        "seconds": round(run.seconds, 2),
        "gen_tokens": sum((r.body.get("timings") or {}).get("predicted_n", 0) for r in run.replies),
        "notes": run.notes,
    }


def run_agenda(url: str, model: str, reps: int, out: Path) -> list[dict]:
    """Agenda's own eval: a real guild per scenario, judged on the board afterwards."""
    agenda_out = out / ("agenda-" + re.sub(r"[^A-Za-z0-9._-]", "_", model))
    cmd = ["uv", "run", "--no-project", "--python", "3.13"]
    for package in AGENDA_WITH:
        cmd += ["--with", package]
    cmd += ["python", str(ROOT / "tests" / "todo_react" / "run_eval.py"), "--url", url, "--model", model,
            "--variants", "shipped", "--reps", str(reps), "--out", str(agenda_out)]
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    results_file = agenda_out / "results.json"
    if proc.returncode != 0 or not results_file.exists():
        tail = (proc.stderr or proc.stdout)[-600:]
        return [{"app": "Agenda", "agent": "task_orchestrator", "case": "(eval)", "released": False, "passed": False,
                 "problem": f"Agenda eval failed: {tail}", "retried": False, "calls": 0, "seconds": 0,
                 "gen_tokens": 0, "notes": [], "rep": 0}]
    rows = []
    for r in json.loads(results_file.read_text()):
        rows.append({
            "app": "Agenda", "agent": "task_orchestrator", "case": r["scenario"], "released": False,
            "passed": bool(r["passed"]), "problem": "; ".join(r.get("problems") or []), "retried": False,
            "calls": r.get("model_calls", 0), "seconds": r.get("seconds", 0), "gen_tokens": 0, "notes": [],
            "rep": r.get("rep", 0),
        })
    return rows


# A case slower than this passes, but a user would wait that long for one reply.
SLOW_SECONDS = 60


def summarize(results: list[dict]) -> str:
    models = list(dict.fromkeys(r["model"] for r in results))
    apps = list(dict.fromkeys(r["app"] for r in results))

    def rate(rows):
        return f"{sum(r['passed'] for r in rows)}/{len(rows)}" if rows else "-"

    lines = ["## By app", "", "| App | " + " | ".join(models) + " |", "|---|" + "---|" * len(models)]
    for app in apps:
        cells = [rate([r for r in results if r["model"] == m and r["app"] == app]) for m in models]
        lines.append(f"| {app} | " + " | ".join(cells) + " |")
    released = [r for r in results if r["released"]]
    lines.append("| **Released apps** | " + " | ".join(rate([r for r in released if r["model"] == m]) for m in models)
                 + " |")
    lines.append("| **All** | " + " | ".join(rate([r for r in results if r["model"] == m]) for m in models) + " |")
    lines.append("| Median seconds per case | " + " | ".join(
        _median([r["seconds"] for r in results if r["model"] == m]) for m in models) + " |")
    lines.append(f"| Cases over {SLOW_SECONDS} s | " + " | ".join(
        str(sum(r["seconds"] > SLOW_SECONDS for r in results if r["model"] == m)) for m in models) + " |")
    lines.append("| Passed only after a retry | " + " | ".join(
        str(sum(r["retried"] and r["passed"] for r in results if r["model"] == m)) for m in models) + " |")

    lines += ["", "## By case", "", "| App | Case | " + " | ".join(models) + " |",
              "|---|---|" + "---|" * len(models)]
    for app, case in dict.fromkeys((r["app"], r["case"]) for r in results):
        cells = [rate([r for r in results if r["model"] == m and r["app"] == app and r["case"] == case])
                 for m in models]
        lines.append(f"| {app} | {case} | " + " | ".join(cells) + " |")

    lines += ["", "## Failures", ""]
    for m in models:
        fails = [r for r in results if r["model"] == m and not r["passed"]]
        lines.append(f"### {m} ({len(fails)})")
        for r in fails:
            lines.append(f"- {r['app']} / {r['case']} (rep {r['rep']}): {r['problem'][:300]}")
        lines.append("")
    return "\n".join(lines)


def _median(values: list[float]) -> str:
    if not values:
        return "-"
    values = sorted(values)
    return f"{values[len(values) // 2]:.1f}"


def main() -> None:
    from cases import all_cases

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", required=True, help="OpenAI-compatible base URL, such as http://127.0.0.1:8080/v1")
    parser.add_argument("--model", action="append", required=True, help="model id; repeat for several")
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--apps", default="", help="comma-separated app names; default all")
    parser.add_argument("--cases", default="", help="comma-separated case ids; default all")
    parser.add_argument("--agenda", action="store_true", help="also run Agenda's guild eval (needs uv)")
    parser.add_argument("--timeout", type=float, default=300)
    parser.add_argument("--out", default="", help="directory for results.json and summary.md")
    args = parser.parse_args()

    cases = all_cases()
    if args.apps:
        wanted = {a.strip().lower() for a in args.apps.split(",")}
        cases = [c for c in cases if c.app.lower() in wanted]
    if args.cases:
        wanted = set(args.cases.split(","))
        cases = [c for c in cases if c.id in wanted]
    out = Path(args.out or f"model-panel-{time.strftime('%Y%m%d-%H%M%S')}")
    out.mkdir(parents=True, exist_ok=True)

    results: list[dict] = []
    for model in args.model:
        client = Client(args.url, model, args.timeout)
        total = len(cases) * args.reps
        done = 0
        for rep in range(args.reps):
            for case in cases:
                row = run_case(client, case) | {"model": model, "rep": rep}
                results.append(row)
                done += 1
                mark = "PASS" + (" (after retry)" if row["retried"] else "") if row["passed"] else "FAIL " + row["problem"]
                print(f"[{model} {done}/{total}] {case.app:16} {case.id:28} {row['seconds']:6.1f}s {mark[:160]}",
                      flush=True)
                (out / "results.json").write_text(json.dumps(results, indent=1))
        if args.agenda and (not args.apps or "agenda" in args.apps.lower()):
            print(f"[{model}] Agenda eval ({args.reps} reps)...", flush=True)
            for row in run_agenda(args.url, model, args.reps, out):
                results.append(row | {"model": model})
            (out / "results.json").write_text(json.dumps(results, indent=1))

    summary = summarize(results)
    (out / "summary.md").write_text(f"Reps: {args.reps}\n\n{summary}\n")
    print("\n" + summary)
    print(f"\nResults in {out.resolve()}")


if __name__ == "__main__":
    # Run through the importable module, so the cases and the runner share one CaseError.
    sys.path.insert(0, str(HERE))
    import panel

    panel.main()
