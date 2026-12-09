# Todo Guild: tool results back to the orchestrator

This evaluates the Todo Guild with rustic-ai's message-based ReAct pattern. Each lookup reply or
error from the TodoListAgent to the Task Orchestrator's tool call is routed back to it as a new
request. The model then sees the
result and can take the next step, for example listing tasks to find an id and then marking the task
done. No agent keeps a loop: the steps follow from routes, and the flow ends when the model replies
with text only.

## How a request flows

1. **User → orchestrator** (blueprint route 0). The model calls `list_tasks`.
2. **Orchestrator → TodoListAgent** (routes 1–7, unchanged).
3. **TodoListAgent → orchestrator** (new route, `harness.return_route`), for lookups
   (`list_tasks`, `get_task`, `next_task`) and errors:
   - `origin_filter` matches only replies to the orchestrator's own calls. Board refreshes and calls
     from the board's Gateway are left out.
   - A JSONata transformer turns the reply, or an `ErrorMessage`, into a `ChatCompletionRequest` with
     one user message: `list_tasks returned: {...}`.
   - It sets `enrich_with_history`, so the request carries the message chain so far.
   - `route_times` caps the round trips for one user message.
4. **TodoListAgent → chat** (new route, `harness.confirm_route`), for changes. Every write
   (`add_task`, `update_task`, `update_status`, `delete_task`) replies with `TaskChangedResponse`
   (rustic-ai). The route turns it into one chat line, such as `Added "buy milk", due 2026-12-04.`,
   and does not wake the model. A write ends the model's turn, so several writes in one model reply
   give one line each and no fan-out. Marked done is left to route 18, which already says so.
5. **Orchestrator.** `HistoryBasedMemoriesStore` rebuilds the user's request and the earlier results
   from that chain, then the model is called again. It makes another call or replies.
6. **Orchestrator → chat** (route 15, unchanged). Only replies with text reach the chat.

## Variants (`harness.variant_spec`)

| Variant | What the model sees on its next call |
|---|---|
| `shipped` | The packed blueprint as it is (v11 is `words`) |
| `baseline` | Nothing: the blueprint before the return path, with one-way tool calls |
| `routes` | The user's request and each result (`list_tasks returned: …`) |
| `routes_call` | As `routes`, and each result names the call it answers (`You called update_status {…}. Result: …`), taken from the route's `origin.payload` |
| `history_calls` | As `routes`, with `CallAwareHistoryStore`. Since rusticai-llm-agent 1.6.0 the stock store shows the agent its own calls as tool calls, answered by their results, so this matches `routes` |
| `snapshot` | As `routes_call`, and the current tasks with each user message: the board route writes them to guild state (`guild_state_update`) and route 0 adds them as a system message |
| `words` | As `routes_call`, and the model names a task by the user's words (`id: "the meeting"`); TodoListAgent finds it, and words that fit several tasks or none come back as an error naming the candidates |
| `tool_messages` | As `shipped`, and each result comes back as the chat API's own pair: an assistant message carrying the call and a `tool` message answering it, with an id made from the request's message id. Route 22 does this from 12.0.0, so it matches `shipped` once the blueprint is packed again |

Every variant except `baseline` also adds the confirm route and tightens the prompt:
- call `list_tasks` instead of asking for an id;
- ask when several tasks match;
- changes are confirmed to the user directly, so stop once every change is made.

## The suite

- **`test_todo_react_flow.py`** checks the flow's contract with a scripted model. It needs no model
  server, so it can run in CI. It checks that:
  - lookup results and errors come back, and the model gets them on its next call;
  - writes and board refreshes never wake the model;
  - each change in one model reply is confirmed in the chat exactly once;
  - replies that only call tools stay out of the chat;
  - `route_times` caps the round trips.
- **`run_eval.py` with `scenarios.json`** scores the variants against a live model.
  - Each run boots a fresh guild, seeds six tasks, sends one message, then judges the board afterwards
    and the chat.
  - Measures:
    - passed: every expected effect and no other change;
    - wrong change;
    - repeated write;
    - asked the user for an id;
    - replied (an answer or a confirmation);
    - model calls;
    - seconds.
  - Scenarios: mark done, push back, delete, rename, new deadline, two changes in one message, an
    ambiguous name (must ask), a missing task, a question, listing all tasks, add, and three adds in one message.

## Running

Both run the packed blueprint, `build/blueprints/ai.rustic.todo.json`, so pack it first from the
rustic-apps root:

```bash
make pack blueprints APPS=apps/todo
```

The guild's needs are bound from `bindings.yaml`, a test bindings file in Forge's format
(implementations, profiles and bindings by level): the model is `harness.RecordingLLMResolver`
and files go to a temporary folder. The harness resolves the bindings as Forge does at guild
creation and writes them into the spec's `dependency_map`; the blueprint itself binds nothing.

The contract tests need no model server or keys, and run in the check workflow (`make todo-tests`):

```bash
uv run --no-project --python 3.13 --with rusticai-core==1.5.4 --with rusticai-llm-agent==1.5.2 --with pytest make todo-tests PYTHON=python
```

The eval needs a model server with an OpenAI-compatible API, so it runs by hand. To try unreleased
rustic-ai changes, use `--with-editable ../rustic-ai/core --with-editable ../rustic-ai/llm-agent`
instead of the released packages:

```bash
uv run --no-project --python 3.13 --with rusticai-core==1.5.4 --with rusticai-llm-agent==1.5.2 python tests/todo_react/run_eval.py --url http://127.0.0.1:55262/v1 --model rustic/gemma-4-e2b-it --reps 3
```

`--variants`, `--scenarios` and `--max-round-trips` narrow a run. Results go to `--out`
(`results.json`, `summary.md`).

## Results

Gemma 4 E2B. The scorer checks the exact field that changed: pushing back an appointment must
move its start and add no deadline, and "by tomorrow 9am" must be a deadline at 09:00.

| Scenario (runs) | v9 | `snapshot` | v11 (`words`) |
|---|---|---|---|
| 16 scenarios (×3) | 40/48 | 45/48 | **48/48** |
| model calls, seconds (avg) | 1.8, 5.4 s | 1.1, 4.2 s | 1.2, 3.1 s |
| ambiguous: "mark the meeting done" | 0/3 | 3/3 (1/5 earlier) | 3/3, then 5/5 |
| add_by_time: "add send invoice by tomorrow 9am" | 2/3 | 0/3 | 3/3, then 5/5 |

What fixed each issue found in Studio:

| Issue | Cause | Fix |
|---|---|---|
| "push the dentist appointment back 2 days" added a deadline | Gemma always sends the move as `deadline` (10/10), and the agent gave a task without a deadline one | TodoListAgent: a shift, or a new date for an appointment (a start to come, no deadline), moves its start; a date without a time keeps the task's time of day |
| "move it to next tuesday" did the same | as above | as above |
| "add … by tomorrow 9am" became a start time | Gemma drops "by" and picks `start_time`, or fills both fields | the prompt says to keep "by" in the copied words; TodoListAgent reads a start time phrased "by …"/"due …" as the deadline |
| "mark the meeting done" changed one of two meetings | the model picks a task from the list; prompts didn't stop it (1/5) | the model passes the user's words; TodoListAgent matches them and reports several matches as an error, so the model asks |
| rename asked the user for an id | the model had to look the name up first | as above: no lookup needed |
| task tables and errors in the chat | routes 16, 17 and 20 send every reply to the chat | replies to the orchestrator's own calls stay out of the chat; the model answers |
| the model's reasoning in the chat | Gemma writes text beside its tool calls, and route 15 forwards any text | route 15 forwards text only from replies without tool calls |
| "push back" renamed the task to "the dentist appointment" | Gemma repeats the words it found the task by as `todo` (17 runs that the old scorer passed) | `update_task` ignores a `todo` that repeats those words; the scorer now fails any rename nobody asked for |

### Results as a `tool` message (route 22)

Route 22 used to send each result back as a user message, `You called list_tasks {…}. Result: {…}`.
The model's own call never appears in its history (it leaves as a typed request, not a chat
reply), so the model saw a user asking for tasks followed by text about a call, and could make
the call again. In Studio, Qwen 3.5 0.8B called `list_tasks` seven times for "show me all my
tasks" until `route_times` stopped the loop, and the chat got no reply. Sending the call and its
result as an assistant message and a `tool` message fixes it:

| Model, scenarios (runs) | before (user message) | `tool_messages` |
|---|---|---|
| Gemma 4 E2B, 17 scenarios (×3) | 50/51, 2 repeated writes, 1.3 calls, 4.9 s | 50/51, 0 repeated writes, 1.2 calls, 3.7 s |
| Qwen 3.5 0.8B, 6 lookup scenarios (×3) | 10/18, 7 wrong changes, 2.4 calls, 4.3 s | 10/18, 1 wrong change, 1.9 calls, 2.9 s |
| Qwen 3.5 0.8B, `list_all`: model calls per run | 4, 2, 5 | 2, 2, 2 |

The two Gemma failures made one model call each, so route 22 played no part.

## Known gaps

- **A model that answers after a write** is not woken, so it can't add a summary; the confirmation
  line is the answer.
- Name matching is word-based ("groceries" finds "Buy groceries"); a synonym ("shopping") doesn't
  match, and the model then asks.
