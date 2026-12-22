"""Run the Todo app's packed blueprint in-process, with a scripted or a live model.

The harness builds variants of the blueprint, boots a guild per run, seeds a task board, sends a
user message and records everything the evaluation needs: each model request and reply, what reached
the chat, and the board before and after.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Any, Callable, ClassVar, Optional
import urllib.request
from uuid import uuid4

from rustic_ai.core.agents.testutils import ProbeAgent
from rustic_ai.core.agents.utils.user_proxy_agent import UserProxyAgent
from rustic_ai.core.guild.agent_ext.depends import DependencyResolver
from rustic_ai.core.guild.agent_ext.depends.llm.llm import LLM
from rustic_ai.core.guild.agent_ext.depends.llm.models import (
    ChatCompletionRequest,
    ChatCompletionResponse,
)
from rustic_ai.core.guild.builders import AgentBuilder, GuildBuilder
from rustic_ai.core.guild.dsl import GuildSpec
from rustic_ai.core.guild.metastore.database import Metastore
from rustic_ai.core.messaging import Message, Priority
from rustic_ai.core.utils.basic_class_utils import get_qualified_class_name
from rustic_ai.llm_agent.memories.history_memories_store import HistoryBasedMemoriesStore
from rustic_ai.router.models import Router, RouteInput, RouterResult

# Written by `make pack blueprints` at the root of rustic-apps.
BLUEPRINT = Path(__file__).resolve().parents[2] / "build/blueprints/ai.rustic.todo.json"
APP_ID = "ai.rustic.todo"
# The test bindings: which resolver each need gets (see bindings.yaml).
BINDINGS = Path(__file__).resolve().parent / "bindings.yaml"
TODO = "rustic_ai.core.agents.planners.todolist_agent."
CHAT_REQUEST = get_qualified_class_name(ChatCompletionRequest)
ORCHESTRATOR = "Task Orchestrator"
WRITE_TOOLS = {"add_task", "update_task", "update_status", "delete_task"}

# ---------------------------------------------------------------------------------------------------
# Variants of the blueprint
# ---------------------------------------------------------------------------------------------------

TOOL_NAMES = {
    "AddTaskRequest": "add_task",
    "ListTasksRequest": "list_tasks",
    "GetTaskRequest": "get_task",
    "UpdateStatusRequest": "update_status",
    "DeleteTaskRequest": "delete_task",
    "NextTaskRequest": "next_task",
    "UpdateTaskRequest": "update_task",
}

OLD_PROMPT_LINE = (
    "- If user refers to a task by description instead of ID, ask for clarification or use list_tasks first"
)
NEW_PROMPT_LINES = (
    "- When the user names a task by its words, call list_tasks first, then use the id from the result. "
    "Never ask the user for an id\n"
    "- If more than one task matches, ask which one, naming each by its words\n"
    "- When the user asks for several changes, make all of them in the same reply: one call for each "
    'change, in one response. For example, "add milk and eggs" is two add_task calls at once\n'
    "- Results of list_tasks, get_task and next_task, and any errors, come back to you as a message. "
    "Changes (add_task, update_task, update_status, delete_task) are shown to the user directly and "
    "do not come back to you, so you get no later chance to make a change you left out"
)
# Earlier wordings, so one_way_spec can strip them from older blueprints.
PREVIOUS_PROMPT_LINES = (
    "- When the user names a task by its words, call list_tasks first, then use the id from the result. "
    "Never ask the user for an id\n"
    "- If more than one task matches, ask which one, naming each by its words\n"
    "- Results of list_tasks, get_task and next_task, and any errors, come back to you as a message. "
    "Changes (add_task, update_task, update_status, delete_task) are confirmed to the user directly, "
    "so once you have made every change the user asked for, stop",
    "- When the user names a task by its words, call list_tasks first, then use the id from the result. "
    "Never ask the user for an id\n"
    "- If more than one task matches, ask which one, naming each by its words\n"
    "- Each tool result comes back to you as a message. Once the results show the request is done, "
    "reply to the user in one or two sentences and make no more calls",
)


def return_route(show_call: bool, max_round_trips: int, history: int) -> dict[str, Any]:
    """One route for every TodoListAgent reply to a call the orchestrator made.

    ``origin_filter`` limits it to replies to the orchestrator's calls, so board refreshes (sent in
    reply to a state update) and calls from the board's Gateway never reach the model. One rule means
    one ``route_times`` counter, which caps the round trips for a user message.

    Write replies (``TaskChangedResponse``) don't come back: several writes in one model reply would
    each wake the model on a branch of its own. ``confirm_route`` shows them in the chat instead.
    """
    names = json.dumps(TOOL_NAMES).replace('"', "'")
    call = (
        "'You called ' & $tool & ' ' & $string($.origin.payload) & '. Result: '"
        if show_call
        else "$tool & ' returned: '"
    )
    handler = (
        "("
        f"$names := {names};"
        "$tool := $lookup($names, $substringAfter($.origin.format, 'todolist_agent.'));"
        "$isError := $contains($.format, 'ErrorMessage');"
        "$skip := $contains($.format, 'TaskUnblockedEvent') or $contains($.format, 'TaskCompletedEvent')"
        " or $contains($.format, 'TaskChangedResponse');"
        "$result := $isError ? ('it failed: ' & $string($.payload.error_message)) : $string($.payload);"
        f"($tool and $not($skip)) ? {{'format': '{CHAT_REQUEST}', 'enrich_with_history': {history},"
        f" 'payload': {{'messages': [{{'role': 'user', 'content': {call} & $result}}]}}}} : null"
        ")"
    )
    return {
        "agent": {"name": "Todo Agent"},
        "origin_filter": {"origin_sender": {"name": ORCHESTRATOR}},
        "destination": {"topics": "ORCHESTRATE"},
        "route_times": max_round_trips,
        "transformer": {"style": "content_based_router", "handler": handler},
    }


def tool_message_handler(history: int) -> str:
    """The return route's transformer for ``tool_messages``: the reply comes back as the standard pair
    of chat messages, an assistant message carrying the call and a ``tool`` message with its result.

    The call's id is made from the id of the request the orchestrator sent, so the pair matches.
    The assistant message names the call in its text as well: the history store drops repeated
    messages by their text, and an empty text would drop every earlier call but the first while
    keeping their results.
    """
    names = json.dumps(TOOL_NAMES).replace('"', "'")
    return (
        "("
        f"$names := {names};"
        "$tool := $lookup($names, $substringAfter($.origin.format, 'todolist_agent.'));"
        "$isError := $contains($.format, 'ErrorMessage');"
        "$skip := $contains($.format, 'TaskUnblockedEvent') or $contains($.format, 'TaskCompletedEvent')"
        " or $contains($.format, 'TaskChangedResponse');"
        "$result := $isError ? ('it failed: ' & $string($.payload.error_message)) : $string($.payload);"
        "$args := $string($.origin.payload);"
        "$id := 'call_' & $string($.origin.id);"
        f"($tool and $not($skip)) ? {{'format': '{CHAT_REQUEST}', 'enrich_with_history': {history},"
        " 'payload': {'messages': ["
        "{'role': 'assistant', 'content': $tool & ' ' & $args, 'tool_calls': [{'id': $id, 'type': 'function',"
        " 'function': {'name': $tool, 'arguments': $args}}]},"
        " {'role': 'tool', 'tool_call_id': $id, 'content': $result}]}} : null"
        ")"
    )


def confirm_route() -> dict[str, Any]:
    """Show each change the orchestrator made as a short line in the chat, without waking the model.

    A task marked done already gets "Task ... has been marked as done." from the completed event.
    """
    handler = (
        "("
        "$t := $.payload.task; $a := $.payload.action;"
        "$verb := $a = 'added' ? 'Added' : ($a = 'deleted' ? 'Deleted' : 'Updated');"
        "$starts := ($a != 'deleted' and $toMillis($t.start_time) > $millis())"
        " ? (', starts ' & $replace($substring($t.start_time, 0, 16), 'T', ' ')) : '';"
        "$due := ($a != 'deleted' and $t.deadline) ? (', due ' & $substring($t.deadline, 0, 10)) : '';"
        "$state := ($a = 'updated' and $t.status != 'pending') ? (' (' & $t.status & ')') : '';"
        "($a = 'updated' and $t.status = 'done') ? null :"
        " {'format': 'rustic_ai.core.ui_protocol.types.TextFormat',"
        "  'payload': {'text': $verb & ' \"' & $t.todo & '\"' & $starts & $due & $state & '.'}}"
        ")"
    )
    return {
        "agent": {"name": "Todo Agent"},
        "origin_filter": {"origin_sender": {"name": ORCHESTRATOR}},
        "message_format": TODO + "TaskChangedResponse",
        "destination": {"topics": "user_message_broadcast"},
        "process_status": "completed",
        "route_times": -1,
        "transformer": {"style": "content_based_router", "handler": handler},
    }


SNAPSHOT_KEY = "todo_board"
LOOKUP_LINE = (
    "- When the user names a task by its words, call list_tasks first, then use the id from the result. "
    "Never ask the user for an id\n"
)
SNAPSHOT_LINE = (
    "- Each user message comes with the current tasks and their ids. When the user names a task by its "
    "words, use the id from that list; you don't need list_tasks for it. Never ask the user for an id\n"
)


PROMPT_EDITS = (
    (
        "- If the user mentions a date or time, put their words in deadline (when it is due) or start_time "
        "(when to do it). Leave start_time empty unless the user gives one\n",
        '- A date the task is due by ("by friday", "due tomorrow 9am", "before monday") goes in deadline. '
        'A time the task happens at, such as an appointment on "monday 10am", goes in start_time. Never put '
        "the same words in both, and leave start_time empty unless the user gives one\n",
    ),
    (
        '- To move a task\'s date, put the change in update_task, such as "+2 days" or "push back a week"\n',
        '- To move a task, change the time it has in update_task: start_time if the task list shows "starts", '
        'deadline if it shows "due". Use the user\'s words, such as "+2 days" or "next tuesday"\n',
    ),
)


WORDS_LINE = (
    '- To change a task, put the user\'s own words for it in id, such as "buy groceries" or "the meeting"; '
    "the task is found from them, so you don't need list_tasks first. If the result says the words fit more "
    "than one task, ask the user which one, naming each. Never ask the user for an id\n"
)
QUIET_GUARD = f"($.origin.sender.name = '{ORCHESTRATOR}' and $not($.payload.refresh = true)) ? null : "
QUIET_FORMATS = ("ListTasksResponse", "GetTaskResponse")


def quiet_tool_output(spec: dict[str, Any]) -> None:
    """Keep task tables and errors from the orchestrator's own calls out of the chat: the model gets
    them and answers for itself. Board refreshes and the Gateway's calls still show."""
    for route in spec["routes"]["steps"]:
        fmt = (route.get("message_format") or "").rsplit(".", 1)[-1]
        if (route.get("agent") or {}).get("name") != "Todo Agent" or route.get("origin_filter"):
            continue
        if fmt in QUIET_FORMATS or fmt == "ErrorMessage":
            handler = route["transformer"]["handler"]
            if not handler.startswith(QUIET_GUARD):
                route["transformer"]["handler"] = QUIET_GUARD + "(" + handler + ")"


CALL_GUARD = "$count($.payload.choices[0].message.tool_calls) > 0 ? null : "


def quiet_reasoning(spec: dict[str, Any]) -> None:
    """Keep text the model writes beside its tool calls out of the chat: it is reasoning, and the
    calls' confirmations or its next reply say what happened."""
    for route in spec["routes"]["steps"]:
        if (route.get("agent") or {}).get("name") == ORCHESTRATOR and (route.get("message_format") or "").endswith(
            "ChatCompletionResponse"
        ):
            handler = route["transformer"]["handler"]
            if not handler.startswith(CALL_GUARD):
                route["transformer"]["handler"] = CALL_GUARD + "(" + handler + ")"


def loud_tool_output(spec: dict[str, Any]) -> None:
    for route in spec["routes"]["steps"]:
        handler = (route.get("transformer") or {}).get("handler") or ""
        for guard in (QUIET_GUARD, CALL_GUARD):
            if handler.startswith(guard):
                route["transformer"]["handler"] = handler = handler.removeprefix(guard)[1:-1]


COPY_EDIT = (
    '- For start_time and deadline, copy the user\'s own words for the date and time, such as "friday", '
    '"tomorrow 5pm" or "Dec 15". Never work out a date yourself\n',
    '- For start_time and deadline, copy the user\'s own words for the date and time, keeping "by", "due" '
    'or "before", such as "by friday", "tomorrow 5pm" or "Dec 15". Never work out a date yourself\n',
)


def add_snapshot(spec: dict[str, Any]) -> None:
    """Show the model the current tasks with every user message, so it needn't look names up.

    The board-refresh route (Todo Agent ListTasksResponse with ``refresh``) also writes one line per
    task to guild state. Route 0 (user -> orchestrator) adds those lines to the request as a system
    message. No code: a ``guild_state_update`` on one route and a transformer on the other.
    """
    routes = spec["routes"]["steps"]
    board = next(
        r
        for r in routes
        if (r.get("agent") or {}).get("name") == "Todo Agent" and r.get("message_format") == TODO + "ListTasksResponse"
    )
    line = (
        "'- ' & id & ': ' & todo & ' [' & status & ']'"
        " & ($toMillis(start_time) > $millis() ? ', starts ' & $replace($substring(start_time, 0, 16), 'T', ' ') : '')"
        " & (deadline ? ', due ' & $replace($substring(deadline, 0, 16), 'T', ' ') : '')"
    )
    board["guild_state_update"] = {
        "update_format": "json-merge-patch",
        "state_update": (
            "($p := $.untransformed.payload; $p.refresh ? "
            f"{{'{SNAPSHOT_KEY}': $count($p.tasks) = 0 ? '(no tasks)' : $join($p.tasks.({line}), '\n')}} : null)"
        ),
    }
    first = routes[0]
    assert first.get("message_format") == CHAT_REQUEST and not first.get("transformer"), "route 0 changed"
    first["transformer"] = {
        "style": "content_based_router",
        "handler": (
            f"($board := $.guild_state.{SNAPSHOT_KEY}; {{'format': '{CHAT_REQUEST}', 'payload': $board ? "
            "$merge([$.payload, {'messages': $append([{'role': 'system', 'content': "
            "'Current tasks (id: task [status], times):\n' & $board}], $.payload.messages)}]) : $.payload})"
        ),
    }


class CallAwareHistoryStore(HistoryBasedMemoriesStore):
    """The variant that showed the agent its own tool calls.

    The stock store does that now (rusticai-llm-agent 1.6.0): each typed message the agent sent to a
    tool becomes its tool call, and the reply routed back becomes the call's result. The class stays
    so ``history_calls`` remains a variant to compare.
    """

    memory_type: str = "history_based_with_calls"  # type: ignore[assignment]


STORE_KINDS = {get_qualified_class_name(HistoryBasedMemoriesStore), get_qualified_class_name(CallAwareHistoryStore)}


def answers_the_orchestrator(route: dict[str, Any]) -> bool:
    """Whether a route carries what the Todo Agent did for the orchestrator: the return or the confirm route."""
    sender = ((route.get("origin_filter") or {}).get("origin_sender") or {}).get("name")
    return (route.get("agent") or {}).get("name") == "Todo Agent" and sender == ORCHESTRATOR


def the_return_route(spec: dict[str, Any]) -> dict[str, Any]:
    """The route that takes the Todo Agent's reply back to the orchestrator."""
    [route] = [
        r
        for r in spec["routes"]["steps"]
        if answers_the_orchestrator(r) and (r.get("destination") or {}).get("topics") == "ORCHESTRATE"
    ]
    return route


def shipped_spec() -> dict[str, Any]:
    return copy.deepcopy(json.loads(BLUEPRINT.read_text())["spec"])


def one_way_spec() -> dict[str, Any]:
    """The bundled blueprint with the return path taken out, so variants start from one-way tool calls."""
    spec = shipped_spec()
    spec["routes"]["steps"] = [r for r in spec["routes"]["steps"] if not answers_the_orchestrator(r)]
    props = next(a for a in spec["agents"] if a["name"] == ORCHESTRATOR)["properties"]
    props["llm_request_wrappers"] = [w for w in props["llm_request_wrappers"] if w.get("kind") not in STORE_KINDS]
    # Take the task list out: route 0's transformer, the board route's state update, its prompt lines.
    if spec["routes"]["steps"][0].get("transformer", {}).get("handler", "").find(SNAPSHOT_KEY) >= 0:
        spec["routes"]["steps"][0].pop("transformer")
    for route in spec["routes"]["steps"]:
        if SNAPSHOT_KEY in json.dumps(route.get("guild_state_update") or {}):
            route.pop("guild_state_update")
    loud_tool_output(spec)
    prompt = props["default_system_prompt"].replace(SNAPSHOT_LINE, LOOKUP_LINE).replace(WORDS_LINE, LOOKUP_LINE)
    for old, new in (*PROMPT_EDITS, COPY_EDIT):
        prompt = prompt.replace(new, old)
    props["default_system_prompt"] = prompt
    for lines in (NEW_PROMPT_LINES, *PREVIOUS_PROMPT_LINES):
        props["default_system_prompt"] = props["default_system_prompt"].replace(lines, OLD_PROMPT_LINE)
    assert OLD_PROMPT_LINE in props["default_system_prompt"], "blueprint prompt changed; update the eval"
    return spec


def variant_spec(name: str, max_round_trips: int = 6, history: int = 16) -> dict[str, Any]:
    """The blueprint spec for one variant.

    - ``shipped``: the bundled blueprint exactly as it is.
    - ``baseline``: one-way tool calls (the blueprint before the return path).
    - ``routes``: results go back to the orchestrator; the stock history store shows it the request
      and the results.
    - ``routes_call``: as ``routes``, and each result message also names the call it answers
      (taken from the route's origin, no code).
    - ``history_calls``: as ``routes``, and a history store that also shows the agent its own calls.
    - ``tool_messages``: the shipped blueprint, with each result sent back as the model's call and a
      ``tool`` message answering it (``tool_message_handler``).
    """
    if name == "shipped":
        return shipped_spec()
    if name == "tool_messages":
        spec = shipped_spec()
        route = the_return_route(spec)
        route["transformer"]["handler"] = tool_message_handler(history)
        route["route_times"] = max_round_trips
        return spec
    spec = one_way_spec()
    if name == "baseline":
        return spec
    if name not in ("routes", "routes_call", "history_calls", "snapshot", "words"):
        raise ValueError(f"Unknown variant {name}")
    props = next(a for a in spec["agents"] if a["name"] == ORCHESTRATOR)["properties"]
    props["default_system_prompt"] = props["default_system_prompt"].replace(OLD_PROMPT_LINE, NEW_PROMPT_LINES)
    store = CallAwareHistoryStore if name == "history_calls" else HistoryBasedMemoriesStore
    props["llm_request_wrappers"].insert(0, {"kind": get_qualified_class_name(store)})
    spec["routes"]["steps"].append(return_route(name in ("routes_call", "snapshot", "words"), max_round_trips, history))
    spec["routes"]["steps"].append(confirm_route())
    quiet_tool_output(spec)
    quiet_reasoning(spec)
    if name == "words":
        assert LOOKUP_LINE in props["default_system_prompt"]
        props["default_system_prompt"] = props["default_system_prompt"].replace(LOOKUP_LINE, WORDS_LINE)
        for old, new in (PROMPT_EDITS[0], COPY_EDIT):  # "by friday" is a deadline, and keep "by"
            assert old in props["default_system_prompt"], old
            props["default_system_prompt"] = props["default_system_prompt"].replace(old, new)
    if name == "snapshot":
        add_snapshot(spec)
        assert LOOKUP_LINE in props["default_system_prompt"]
        props["default_system_prompt"] = props["default_system_prompt"].replace(LOOKUP_LINE, SNAPSHOT_LINE)
        for old, new in PROMPT_EDITS:
            assert old in props["default_system_prompt"], old
            props["default_system_prompt"] = props["default_system_prompt"].replace(old, new)
    return spec


VARIANTS = ("baseline", "routes", "routes_call", "history_calls", "snapshot", "words", "tool_messages")

# ---------------------------------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------------------------------


def tool_call(name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": "call_" + uuid4().hex[:8],
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


def response(
    prompt: ChatCompletionRequest, content: Optional[str], calls: Optional[list] = None
) -> ChatCompletionResponse:
    return ChatCompletionResponse(
        id=uuid4().hex,
        created=int(time.time()),
        model="eval",
        input_messages=prompt.messages,
        choices=[
            {
                "index": 0,
                "message": {"role": "assistant", "content": content, "tool_calls": calls or None},
                "finish_reason": "tool_calls" if calls else "stop",
            }
        ],
    )


class Scripted:
    """Answers model calls from a list of steps: ("calls", [(name, args), ...]) or ("text", "...").

    A step may also be a function of the request, for steps that depend on what the model was shown.
    When the script runs out it answers with ``fallback``.
    """

    def __init__(self, steps: list, fallback: Any = ("text", "Done.")):
        self.steps = list(steps)
        self.fallback = fallback

    def __call__(self, prompt: ChatCompletionRequest) -> ChatCompletionResponse:
        step = self.steps.pop(0) if self.steps else self.fallback
        if callable(step):
            step = step(prompt)
        kind, value = step
        if kind == "calls":
            return response(prompt, None, [tool_call(n, a) for n, a in value])
        return response(prompt, value)


class Live:
    """An OpenAI-compatible chat completions endpoint, such as Studio's llama-server."""

    def __init__(self, url: str, model: str, timeout: float = 300):
        self.url = url.rstrip("/") + "/chat/completions"
        self.model = model
        self.timeout = timeout

    def __call__(self, prompt: ChatCompletionRequest) -> ChatCompletionResponse:
        data = prompt.model_dump(mode="json", exclude_none=True)
        body = {k: data[k] for k in ("messages", "tools", "tool_choice", "temperature", "max_tokens") if k in data}
        body["model"] = self.model
        request = urllib.request.Request(
            self.url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
        )
        reply = json.load(urllib.request.urlopen(request, timeout=self.timeout))
        message = reply["choices"][0]["message"]
        calls = [
            {"id": c.get("id") or "call_" + uuid4().hex[:8], "type": "function", "function": c["function"]}
            for c in message.get("tool_calls") or []
        ]
        return response(prompt, message.get("content") or None, calls)


@dataclass
class ModelCall:
    request: ChatCompletionRequest
    reply: Optional[ChatCompletionResponse] = None
    seconds: float = 0.0

    @property
    def tool_calls(self) -> list[tuple[str, dict]]:
        if not self.reply:
            return []
        calls = self.reply.choices[0].message.tool_calls or []
        return [(c.function.name, json.loads(c.function.arguments or "{}")) for c in calls]

    @property
    def text(self) -> str:
        return (self.reply.choices[0].message.content or "") if self.reply else ""


class Recorder:
    """Shared by every model the guild creates during a run."""

    backend: Callable[[ChatCompletionRequest], ChatCompletionResponse] = Scripted([])
    calls: list[ModelCall] = []
    inflight = 0
    last_activity = 0.0
    lock = threading.Lock()

    @classmethod
    def reset(cls, backend):
        with cls.lock:
            cls.backend, cls.calls, cls.inflight, cls.last_activity = backend, [], 0, time.monotonic()


class RecordingLLM(LLM):
    @property
    def model(self):
        return "eval"

    def get_config(self):
        return {}

    def completion(self, prompt, model=None):
        record = ModelCall(prompt)
        with Recorder.lock:
            Recorder.calls.append(record)
            Recorder.inflight += 1
            Recorder.last_activity = time.monotonic()
        started = time.monotonic()
        try:
            record.reply = Recorder.backend(prompt)
            return record.reply
        finally:
            record.seconds = time.monotonic() - started
            with Recorder.lock:
                Recorder.inflight -= 1
                Recorder.last_activity = time.monotonic()

    async def async_completion(self, prompt, model=None):
        return self.completion(prompt, model)


class RecordingLLMResolver(DependencyResolver[LLM]):
    def resolve(self, org_id, guild_id, agent_id):
        return RecordingLLM()


class _NoRoute(Router):
    def route(self, request: RouteInput) -> RouterResult:
        return RouterResult(route="", confidence=0.0, reason="the eval leaves routing to the rules and the default")


class NoRouteResolver(DependencyResolver[Router]):
    """The Request Sorter's router for the eval: it never picks a route, so a message takes the route a rule names,
    or the default (the orchestrator). The eval tests the orchestrator; routing has its labelled set in the model
    panel."""

    def resolve(self, org_id, guild_id, agent_id):
        return _NoRoute()


class LocalFiles(DependencyResolver):
    root: ClassVar[str] = tempfile.mkdtemp(prefix="todo-react-eval-fs-")

    def resolve(self, org_id, guild_id, agent_id):
        from fsspec import filesystem
        from fsspec.implementations.dirfs import DirFileSystem

        return DirFileSystem(path=self.root, fs=filesystem("file"))


def resolve_bindings(path: Path, app_id: str) -> dict[str, dict[str, Any]]:
    """The dependency_map a test bindings file gives an app's guild.

    The file is in Forge's format (implementations, profiles and bindings), and each need key
    resolves as Forge resolves it at guild creation: the app's binding, else the organization's
    default. Both test doubles are guild-wide, so neither is bound per agent (launch level).
    """
    import yaml

    document = yaml.safe_load(path.read_text())
    implementations = {impl["id"]: impl for impl in document.get("implementations") or []}
    profiles = {profile["id"]: profile for profile in document.get("profiles") or []}
    order = {"app": 0, "org": 1}
    chosen: dict[str, dict[str, Any]] = {}
    for binding in document.get("bindings") or []:
        level = binding["level"]
        if level not in order:
            raise ValueError(f"{path}: binding level {level!r} must be app or org")
        if level == "app" and binding.get("app_id") != app_id:
            continue
        key = binding["key"]
        if key in chosen and order[chosen[key]["level"]] <= order[level]:
            continue
        chosen[key] = binding
    dependency_map = {}
    for key, binding in chosen.items():
        profile = profiles[binding["profile_id"]]
        impl = implementations[profile["implementation_id"]]
        if binding.get("provided_type") and binding["provided_type"] != impl["provided_type"]:
            raise ValueError(f"{path}: {key} is bound as {binding['provided_type']}, but {impl['id']} provides "
                             f"{impl['provided_type']}")
        dependency_map[key] = {"class_name": impl["class_name"], "properties": dict(profile.get("properties") or {})}
    return dependency_map


# ---------------------------------------------------------------------------------------------------
# Board
# ---------------------------------------------------------------------------------------------------


def default_board(now: Optional[datetime] = None) -> list[dict[str, Any]]:
    """Six tasks, dated relative to now in the system zone."""
    now = (now or datetime.now().astimezone()).replace(microsecond=0)
    day = now.replace(hour=0, minute=0, second=0)

    def at(days: int, hour: int, minute: int = 0) -> str:
        return (day + timedelta(days=days)).replace(hour=hour, minute=minute).isoformat()

    return [
        {"id": "task_a1", "todo": "Buy groceries", "deadline": at(2, 23, 59)},
        {"id": "task_b2", "todo": "Dentist appointment", "start_time": at(5, 10)},
        {"id": "task_c3", "todo": "Write quarterly report", "deadline": at(9, 23, 59)},
        {"id": "task_d4", "todo": "Call mom"},
        {"id": "task_e5", "todo": "Team meeting prep", "deadline": at(1, 9)},
        {"id": "task_f6", "todo": "Client meeting notes"},
    ]


# ---------------------------------------------------------------------------------------------------
# A run
# ---------------------------------------------------------------------------------------------------


@dataclass
class ChatLine:
    sender: str
    format: str
    text: str


@dataclass
class Turn:
    text: str
    model_calls: list[ModelCall]
    chat: list[ChatLine]
    board_before: dict[str, dict]
    board_after: dict[str, dict]
    seconds: float
    timed_out: bool
    started: datetime = field(default_factory=lambda: datetime.now().astimezone())

    @property
    def tool_calls(self) -> list[tuple[str, dict]]:
        return [call for record in self.model_calls for call in record.tool_calls]

    @property
    def replies(self) -> list[str]:
        """Text the orchestrator's model sent to the chat."""
        return [line.text for line in self.chat if line.sender == ORCHESTRATOR and line.text]

    @property
    def confirmations(self) -> list[str]:
        """Lines the Todo Agent's routes sent to the chat: change confirmations, completions and errors."""
        return [line.text for line in self.chat if line.sender == "Todo Agent" and line.format == "TextFormat"]


def _database() -> tuple[str, str]:
    path = os.path.join(tempfile.mkdtemp(prefix="todo-react-eval-db-"), "metastore.db")
    url = f"sqlite:///{path}"
    Metastore.initialize_engine(url)
    Metastore.get_engine(url)
    Metastore.create_db()
    return url, path


def _text_of(payload: dict) -> str:
    return str(payload.get("text") or payload.get("title") or "")


class Session:
    """One guild, booted from a variant spec. Use as a context manager."""

    def __init__(self, spec: dict[str, Any]):
        self.spec = copy.deepcopy(spec)

    def __enter__(self) -> "Session":
        self.spec["id"] = "todo-eval-" + uuid4().hex[:12]
        self.spec.pop("configuration", None)
        self.spec.pop("configuration_schema", None)
        self.spec.setdefault("dependency_map", {}).update(resolve_bindings(BINDINGS, APP_ID))
        builder = GuildBuilder.from_spec(GuildSpec.model_validate(self.spec))
        builder.add_agent_spec(
            AgentBuilder(UserProxyAgent)
            .set_id("eval_user")
            .set_name("Eval User")
            .set_description("Sends the eval's messages")
            .set_properties({"user_id": "eval"})
            .listen_to_default_topic(False)
            .add_additional_topic(UserProxyAgent.get_user_inbox_topic("eval"))
            .build_spec()
        )
        builder.add_agent_spec(
            AgentBuilder(ProbeAgent)
            .set_id("eval_chat")
            .set_name("Eval Chat")
            .set_description("Sees what reaches the chat")
            .listen_to_default_topic(False)
            .add_additional_topic("user_message_broadcast")
            .build_spec()
        )
        self.db_url, self.db_path = _database()
        self.guild = builder.bootstrap(self.db_url, "todo-react-eval")
        tracker = self.guild.execution_engine.agent_tracker
        self._wait(lambda: tracker.get_agent_wrapper(self.guild.id, "eval_chat"), 20)
        self._wait(lambda: tracker.get_agent_wrapper(self.guild.id, "todo_agent"), 20)
        self.probe = tracker.get_agent_wrapper(self.guild.id, "eval_chat").agent
        self.todo = tracker.get_agent_wrapper(self.guild.id, "todo_agent").agent
        return self

    def __exit__(self, *exc):
        self.guild.shutdown()
        try:
            Metastore.drop_db()
        except Exception:
            pass
        try:
            os.remove(self.db_path)
        except OSError:
            pass

    @staticmethod
    def _wait(predicate, seconds: float):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(0.02)
        raise TimeoutError("guild did not reach the expected state")

    def board(self) -> dict[str, dict]:
        return copy.deepcopy(self.todo.get_agent_state().get("tasks") or {})

    def seed(self, tasks: list[dict[str, Any]]):
        """Put tasks on the board through the orchestrator, using a scripted model reply."""
        Recorder.reset(Scripted([("calls", [("add_task", t) for t in tasks])], fallback=("text", "")))
        self._send("seed the board")
        self._wait(lambda: len(self.board()) >= len(tasks), 20)
        self._idle(quiet=0.5, limit=20)

    def _send(self, text: str):
        inner = Message(
            id_obj=self.probe._generate_id(Priority.NORMAL),
            topics="default_topic",
            sender=self.probe.get_agent_tag(),
            format=CHAT_REQUEST,
            payload=ChatCompletionRequest(messages=[{"role": "user", "content": text}]).model_dump(),
        )
        self.probe.publish(UserProxyAgent.get_user_inbox_topic("eval"), inner)

    def _idle(self, quiet: float, limit: float) -> bool:
        """Wait until no model call is running and nothing new reached the chat for ``quiet`` seconds."""
        deadline = time.monotonic() + limit
        seen = -1
        settled_at = time.monotonic()
        while time.monotonic() < deadline:
            count = len(self.probe.get_messages())
            with Recorder.lock:
                busy = Recorder.inflight > 0
                last = Recorder.last_activity
            if count != seen or busy:
                seen = count
                settled_at = time.monotonic()
            elif time.monotonic() - max(settled_at, last) >= quiet:
                return True
            time.sleep(0.05)
        return False

    def turn(self, text: str, backend, quiet: float = 2.0, limit: float = 600) -> Turn:
        """Send one user message and wait until the guild goes quiet."""
        before = self.board()
        chat_before = len(self.probe.get_messages())
        Recorder.reset(backend)
        wall = datetime.now().astimezone().replace(microsecond=0)
        started = time.monotonic()
        self._send(text)
        finished = self._idle(quiet, limit)
        seconds = time.monotonic() - started
        chat = [
            ChatLine(m.sender.name or "", m.format.rsplit(".", 1)[-1], _text_of(m.payload))
            for m in self.probe.get_messages()[chat_before:]
            if m.format != CHAT_REQUEST
        ]
        return Turn(
            text,
            list(Recorder.calls),
            chat,
            before,
            self.board(),
            seconds - (quiet if finished else 0),
            not finished,
            wall,
        )
