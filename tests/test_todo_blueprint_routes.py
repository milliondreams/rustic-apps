"""Route tests for the Todo app's packed blueprint (apps/todo)."""

import json
from pathlib import Path
import unittest

from jsonata import Jsonata

from blueprints import blueprint_path

BLUEPRINT = blueprint_path("ai.rustic.todo")
TODO = "rustic_ai.core.agents.planners.todolist_agent."
ERROR_MESSAGE = "rustic_ai.core.agents.commons.message_formats.ErrorMessage"


def todo_route(message_format):
    blueprint = json.loads(BLUEPRINT.read_text())
    matches = [
        route
        for route in blueprint["spec"]["routes"]["steps"]
        if route.get("agent", {}).get("name") == "Todo Agent"
        and route.get("message_format") == message_format
    ]
    assert len(matches) == 1, f"expected one Todo Agent route for {message_format}"
    return matches[0]


def evaluate(route, payload):
    return Jsonata(route["transformer"]["handler"]).evaluate({"payload": payload})


def task(task_id, todo, status="pending", deadline=None):
    return {
        "id": task_id,
        "todo": todo,
        "status": status,
        "start_time": "2026-12-01T02:29:14.918Z",
        "deadline": deadline,
        "depends_on": [],
    }


class TodoBlueprintRoutesTest(unittest.TestCase):
    def test_a_refresh_updates_the_live_card_and_pins_it_to_the_board(self):
        result = evaluate(
            todo_route(TODO + "ListTasksResponse"),
            {
                "refresh": True,
                "tasks": [
                    task("t1", "Book flights"),
                    task("t2", "Buy milk", deadline="2026-12-02"),
                    task("t3", "Old task", status="done"),
                ],
            },
        )
        self.assertEqual(result["format"], "updateMarkdownFormat")
        payload = result["payload"]
        self.assertEqual(payload["updateId"], "todo_table")
        self.assertIs(payload["pinToBoard"], True)
        self.assertIn("| pending | t1 | Book flights | 2026-12-01 | - | 0 |", payload["text"])
        self.assertIn("| pending | t2 | Buy milk | 2026-12-01 | 2026-12-02 | 0 |", payload["text"])
        self.assertNotIn("Old task", payload["text"])

    def test_a_requested_list_is_a_new_message(self):
        result = evaluate(
            todo_route(TODO + "ListTasksResponse"),
            {"refresh": False, "tasks": [task("t1", "Book flights")]},
        )
        self.assertEqual(result["format"], "MarkdownFormat")
        self.assertNotIn("updateId", result["payload"])
        self.assertNotIn("pinToBoard", result["payload"])
        self.assertIn("Book flights", result["payload"]["text"])

    def test_a_requested_list_of_completed_tasks_shows_them(self):
        result = evaluate(
            todo_route(TODO + "ListTasksResponse"),
            {
                "refresh": False,
                "tasks": [
                    task("t1", "Book flights", status="done"),
                    task("t2", "Buy milk", status="done"),
                ],
            },
        )
        text = result["payload"]["text"]
        self.assertIn("| done | t1 | Book flights | 2026-12-01 | - | 0 |", text)
        self.assertIn("| done | t2 | Buy milk | 2026-12-01 | - | 0 |", text)
        self.assertNotIn("No tasks found", text)

    def test_a_requested_list_shows_every_task_the_agent_returned(self):
        result = evaluate(
            todo_route(TODO + "ListTasksResponse"),
            {
                "refresh": False,
                "tasks": [
                    task("t1", "Book flights"),
                    task("t2", "Buy milk", status="done"),
                ],
            },
        )
        text = result["payload"]["text"]
        self.assertIn("Book flights", text)
        self.assertIn("| done | t2 | Buy milk |", text)

    def test_an_empty_list_says_so(self):
        result = evaluate(
            todo_route(TODO + "ListTasksResponse"), {"refresh": False, "tasks": []}
        )
        self.assertEqual(
            result["payload"]["text"], "No tasks found. Add a task to get started!"
        )

    def test_a_todo_agent_error_is_shown_to_the_user(self):
        route = todo_route(ERROR_MESSAGE)
        self.assertEqual(route["destination"]["topics"], "user_message_broadcast")
        result = evaluate(
            route,
            {
                "agent_type": TODO + "TodoListAgent",
                "error_type": "UNHANDLED_EXCEPTION",
                "error_message": "The deadline must be after the start time.",
            },
        )
        self.assertEqual(result["format"], "rustic_ai.core.ui_protocol.types.TextFormat")
        self.assertEqual(
            result["payload"]["text"],
            "Your tasks weren't changed: The deadline must be after the start time.",
        )


if __name__ == "__main__":
    unittest.main()
