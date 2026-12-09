"""Contract tests for tool results flowing back to the Todo Guild's orchestrator.

They run the bundled blueprint in-process with a scripted model, so they need no model server.
The live-model scores come from run_eval.py.
"""

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from harness import (  # noqa: E402
    ORCHESTRATOR,
    RETURN_ROUTE_DESCRIPTION,
    Scripted,
    Session,
    default_board,
    variant_spec,
)

CANDIDATES = ["shipped", "routes", "routes_call", "history_calls", "snapshot", "words"]


def contents(call):
    """The text of each message the model got; a ``tool`` result is read with the call it answers."""
    texts = []
    for m in call.request.messages:
        text = m.content if isinstance(m.content, str) else json.dumps(m.content)
        for c in getattr(m, "tool_calls", None) or []:
            text = f"{c.function.name} {c.function.arguments}" if m.content is None else f"{text} {c.function.name}"
        if m.role == "tool" and texts:
            texts[-1] = f"{texts[-1]} {text}"
        else:
            texts.append(text)
    return texts


def run(variant, steps, text="mark buy groceries as done", **spec_args):
    with Session(variant_spec(variant, **spec_args)) as session:
        session.seed(default_board())
        return session.turn(text, Scripted(steps), quiet=0.8, limit=30)


LIST_THEN_DONE = [
    ("calls", [("list_tasks", {"status": "all"})]),
    ("calls", [("update_status", {"id": "task_a1", "status": "done"})]),
    ("text", "unused: a write ends the model's turn"),
]
LOOK_UP_TWICE = [
    ("calls", [("list_tasks", {"status": "all"})]),
    ("calls", [("get_task", {"id": "task_a1"})]),
    ("text", "Buy groceries is due soon."),
]


def test_baseline_sends_nothing_back():
    turn = run("baseline", LIST_THEN_DONE)
    assert len(turn.model_calls) == 1
    assert turn.board_after["task_a1"]["status"] == "pending"


@pytest.mark.parametrize("variant", CANDIDATES)
def test_lookups_come_back_until_the_model_answers(variant):
    turn = run(variant, LOOK_UP_TWICE, text="when is buy groceries due?")

    assert len(turn.model_calls) == 3
    second, third = contents(turn.model_calls[1]), contents(turn.model_calls[2])
    assert any("when is buy groceries due?" in c for c in second)
    assert any("task_a1" in c and "list_tasks" in c for c in second)
    assert any("get_task" in c and "task_a1" in c for c in third)
    assert turn.replies == ["Buy groceries is due soon."]


@pytest.mark.parametrize("variant", CANDIDATES)
def test_a_lookup_then_a_change_is_confirmed_in_the_chat(variant):
    turn = run(variant, LIST_THEN_DONE)

    assert len(turn.model_calls) == 2
    assert any("task_a1" in c and "list_tasks" in c for c in contents(turn.model_calls[1]))
    assert turn.board_after["task_a1"]["status"] == "done"
    assert turn.replies == []
    assert turn.confirmations == ["Task 'Buy groceries' has been marked as done."]


def test_routes_call_names_the_call_in_the_result():
    turn = run("routes_call", LOOK_UP_TWICE)
    results = [m.content for m in turn.model_calls[1].request.messages if m.role == "tool"]
    assert any(c.startswith("You called list_tasks") for c in results)


@pytest.mark.parametrize("variant", ["routes", "history_calls"])
def test_history_shows_the_agent_its_own_calls(variant):
    # The history store shows each typed message the agent sent a tool as its own tool call.
    turn = run(variant, LOOK_UP_TWICE)
    messages = turn.model_calls[2].request.messages
    own = [c.function.name for m in messages if m.role == "assistant" for c in m.tool_calls or []]
    assert own == ["list_tasks", "get_task"]


def test_tool_messages_answer_each_call():
    """Each result is a ``tool`` message right after the assistant call it answers, in every round.

    The model reads the result as the answer to its own call, so it does not make the call again.
    A repeated call must not leave a result behind without its call: chat APIs reject a ``tool``
    message no call precedes.
    """
    steps = [
        ("calls", [("list_tasks", {"status": "all"})]),
        ("calls", [("get_task", {"id": "task_a1"})]),
        ("calls", [("list_tasks", {"status": "all"})]),
        ("text", "Buy groceries is due soon."),
    ]
    turn = run("tool_messages", steps, text="when is buy groceries due?")

    assert len(turn.model_calls) == 4
    for call in turn.model_calls[1:]:
        messages = call.request.messages
        assert messages[-2].role == "assistant" and messages[-1].role == "tool"
        assert not any(m.role == "user" and "list_tasks" in str(m.content) for m in messages)
        for i, m in enumerate(messages):
            if m.role == "tool":
                previous = messages[i - 1]
                assert previous.role in ("assistant", "tool"), [x.role for x in messages]
                calls = [c.id for x in messages[:i] if x.role == "assistant" for c in (x.tool_calls or [])]
                assert m.tool_call_id in calls
    last = turn.model_calls[1].request.messages
    assert last[-2].tool_calls[0].function.name == "list_tasks"
    assert "task_a1" in last[-1].content
    assert turn.replies == ["Buy groceries is due soon."]


@pytest.mark.parametrize("variant", CANDIDATES)
def test_errors_come_back_so_the_model_can_recover(variant):
    steps = [
        ("calls", [("update_status", {"id": "task_zz", "status": "done"})]),
        ("calls", [("list_tasks", {"status": "all"})]),
        ("calls", [("update_status", {"id": "task_a1", "status": "done"})]),
    ]
    turn = run(variant, steps)
    assert len(turn.model_calls) == 3
    assert any("task_zz" in c and "No task matches" in c for c in contents(turn.model_calls[1]))
    assert turn.board_after["task_a1"]["status"] == "done"


@pytest.mark.parametrize("variant", CANDIDATES)
def test_tool_only_replies_never_reach_the_chat(variant):
    turn = run(variant, LOOK_UP_TWICE)
    assert [line.text for line in turn.chat if line.sender == ORCHESTRATOR] == ["Buy groceries is due soon."]


@pytest.mark.parametrize("variant", CANDIDATES)
def test_round_trips_are_capped(variant):
    spec = variant_spec(variant, max_round_trips=3)
    cap = next(r["route_times"] for r in spec["routes"]["steps"] if r.get("description") == RETURN_ROUTE_DESCRIPTION)
    with Session(spec) as session:
        session.seed(default_board())
        turn = session.turn(
            "list my tasks",
            Scripted([], fallback=("calls", [("list_tasks", {"status": "all"})])),
            quiet=0.8,
            limit=30,
        )
    # The first call comes from the user's message; each round trip adds one.
    assert len(turn.model_calls) == 1 + cap
    assert not turn.timed_out


@pytest.mark.parametrize("variant", CANDIDATES)
def test_writes_and_board_refreshes_do_not_wake_the_model(variant):
    # The seed turn adds six tasks in one model reply: six write replies and six board refreshes.
    with Session(variant_spec(variant)) as session:
        session.seed(default_board())
        from harness import Recorder

        assert len(Recorder.calls) == 1


@pytest.mark.parametrize("variant", CANDIDATES)
def test_several_changes_in_one_reply_are_each_confirmed_once(variant):
    steps = [
        (
            "calls",
            [
                ("add_task", {"todo": "Buy milk"}),
                ("update_task", {"id": "task_b2", "todo": "Dentist checkup"}),
                ("update_status", {"id": "task_c3", "status": "in_progress"}),
                ("delete_task", {"id": "task_d4"}),
            ],
        )
    ]
    turn = run(variant, steps, text="several changes")
    assert len(turn.model_calls) == 1
    assert sorted(turn.confirmations) == sorted(
        [
            'Added "Buy milk".',
            f'Updated "Dentist checkup", starts {turn.board_after["task_b2"]["start_time"][:16].replace("T", " ")}.',
            f'Updated "Write quarterly report", due {turn.board_after["task_c3"]["deadline"][:10]} (in_progress).',
            'Deleted "Call mom".',
        ]
    )


def test_snapshot_shows_the_model_the_current_tasks_with_each_message():
    with Session(variant_spec("snapshot")) as session:
        session.seed(default_board())
        first = session.turn(
            "mark buy groceries as done",
            Scripted([("calls", [("update_status", {"id": "task_a1", "status": "done"})])]),
            quiet=0.8,
            limit=30,
        )
        second = session.turn("thanks", Scripted([("text", "You're welcome.")]), quiet=0.8, limit=30)

    def task_list(turn):
        return turn.model_calls[0].request.messages[0].content.split("Current tasks", 1)[1]

    assert "task_a1: Buy groceries [pending]" in task_list(first)
    assert "task_b2: Dentist appointment [pending], starts " in task_list(first)
    assert "task_a1: Buy groceries [done]" in task_list(second)


def test_words_find_the_task_and_ambiguity_comes_back_to_the_model():
    steps = [
        ("calls", [("update_status", {"id": "the meeting", "status": "done"})]),
        ("text", "Which meeting: Team meeting prep or Client meeting notes?"),
    ]
    turn = run("words", steps, text="mark the meeting done")
    assert any("matches more than one task" in c for c in contents(turn.model_calls[1]))
    assert turn.board_after == turn.board_before
    # The error goes to the model, not the chat; the chat has only its question.
    assert [line.text for line in turn.chat] == ["Which meeting: Team meeting prep or Client meeting notes?"]

    turn = run("words", [("calls", [("update_status", {"id": "buy groceries", "status": "done"})])])
    assert len(turn.model_calls) == 1 and turn.board_after["task_a1"]["status"] == "done"
