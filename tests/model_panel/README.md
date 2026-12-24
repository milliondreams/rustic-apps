# Model panel

Scores local models on the calls our apps actually make, so a model choice for Studio rests on
the apps rather than on a generic benchmark.

Each case sends one request the way an app sends it and checks the reply the way that app's code
or routes would treat it. The prompts, response formats and tool schemas are not copied into the
panel: they are read from `apps/` when the panel runs, so a changed prompt is tested as it ships.

## What it covers

| App | Released | Agent(s) | Cases | What the app needs from the model |
|---|---|---|---|---|
| Scholar (`uniko-research`) | yes | question context, query, synthesis, follow-up | 10 | Strict JSON for the route's `response_format` (no fences, keys in order), one correction retry with the app's own message; status rules (`answered` needs findings and no gaps); ignores instructions in evidence |
| Rustic Assistant (`rustic-assistant`) | yes | memory assistant | 6 | `web_scrape` calls within the app's limits (≤4 calls, ≤8 links, depth 0–3), after at most one rejected reply as the app allows; answer after the tool result, citing the URL; recover from a failed scrape; use memories; ignore instructions in pages and memories |
| Scout (`researcher`) | yes | answerer | 3 | Answer from a 20,000-character context in ≤3 sentences, including a fact near its end; say so when the answer is absent |
| Debate Club (`debate-simulator`) | yes | actors | 4 | One paragraph, ≤7 sentences, a belief line route 01 reads (`**Belief:**` or the other forms it accepts) of ≤8 words, in character; the request carries the debate so far, as the debaters' history store builds it |
| Council (`llm-council`) | yes | members, reviewer, chair | 5 | Members answer in role; the reviewer ranks in `1. [Response_X] - reason` form and puts the wrong answer last; the chair keeps the right facts |
| Model Explorer (`multi-llm`) | yes | chat | 2 | Plain chat, including a follow-up that refers to its own earlier answer |
| Starter Chat | no | chat | 2 | Plain chat |
| Data Desk (`data-analyst`) | no | ReAct analyst, enrichment | 3 | Data tool calls with valid arguments, after at most one retry on an `invalid_arguments` error as `ReActAgent` allows; enrichment JSON |
| Clipper (`personal-workspace`) | no | planner | 2 | The next API tool call in a workflow |
| Scholar, Council, Agenda | as above | Request Sorter (LLM router) | one per labelled item | The route its labelled set wants, read as the scope agent reads it: a reply it can't parse, or one below the app's `min_confidence`, takes the default route |
| Agenda (`todo`) | no | task orchestrator | `--agenda` | Runs the existing guild-level eval in `tests/todo_react/` and folds its results in |

A reply the app would reject fails the case. That includes an empty reply, a reply with
reasoning and no content (the apps treat that as an error), and a `finish_reason` other than
`stop` where text was expected.

## Running it

Start an OpenAI-compatible server with the models, for example Studio's bundled llama-server in
router mode with Studio's model cache:

```bash
LLAMA_CACHE="$HOME/Library/Application Support/Rustic Studio/llama/cache" \
  llama-server --port 18090 --models-preset models.ini --models-max 1
```

Then run the panel (stdlib only, Python 3.11+):

```bash
python3 tests/model_panel/panel.py --url http://127.0.0.1:18090/v1 \
  --model rustic/gemma-4-e2b-it --model rustic/granite-4.2-3b --reps 3 --agenda --out /tmp/panel
```

- `--reps` repeats each case (default 3); model output varies, so one run says little.
- `--apps` and `--cases` pick a subset by name.
- `--agenda` also runs the Agenda guild eval, which needs `uv` and a packed
  `build/blueprints/ai.rustic.todo.json`.
- `--timeout` is the limit per request in seconds (default 300).

`--out` gets `results.json` (one row per case and rep) and `summary.md`: pass rates by app and by
case, median seconds per case, cases slower than 60 s (they pass, but a user waits that long for
one reply), cases that passed only after a retry (Scholar's correction, or the `invalid_arguments`
retry Data Desk and Rustic Assistant allow), and every failure with its reason. A case that takes over 120 s in all
fails, however good its reply.

## Checks without a model

```bash
uv run --no-project --python 3.13 --with pytest python -m pytest tests/model_panel -q
```

These catch drift between the panel and the apps (a renamed prompt file, a changed response
format, a missing tool) and test the checks on known good and bad replies.

## Labelled routing sets

Each app with a scope agent has a set in `routing/<app>.json`: its starter prompts, which must go to the route
the set names, and cases the maker labelled with the route they want. `fixtures/routing.json` holds the request
the LLM router sends for each item, built from the app's packed blueprint by rustic-ai's own `LLMRouter`; an item
one of the app's rules decides never reaches the router and is not a case. Regenerate it when a set, an app's
routes or the router change; the command is in `gen_routing.py`. A configuration that sends one of its own
starter prompts elsewhere shouldn't ship.

### The larger set for Council

`routing_eval/llm-council.json` has 400 requests for judging Council's router, in 23 categories: 242 to
`research`, 100 to `discuss` and 58 labelled `either`, where both routes are fair and neither is scored. It is kept out of `routing/`, so the panel doesn't run it.

- **The label rule:** a request is `research` when looking things up could make the answer better. It is `discuss`
  when there is nothing to look up: feelings and personal choices, values and taste, creative writing, sums that
  give all their facts, and follow-ups that rework the last answer.
- **The split:** use the 106 `dev` items to improve the router's description and examples. Judge the result on
  the 294 `test` items, and never copy one of those into the router's examples.

## Tool schemas

`fixtures/tools.json` holds the tool schemas Rustic Assistant and Data Desk send, generated from
rustic-ai's own classes. Regenerate it when the pinned packages change; the command is in
`gen_tools.py`.

## Adding a case

Add it to the app's function in `cases.py`. Build the request as the app does (read its prompt
with `prompt()`, its schema with `route_schemas()`), and raise `CaseError` for any reply the app
would not accept. Check what the app checks, not more: a case that fails a reply the app would
use measures the panel, not the model.
