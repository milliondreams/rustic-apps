"""Route tests for the Todo app's packed blueprint (apps/todo)."""

import json
from pathlib import Path
import unittest

from jsonata import Jsonata

from blueprints import PROXY_FORWARD_ID, blueprint_path, route_decision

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
        and not from_gateway(route)
    ]
    assert len(matches) == 1, f"expected one Todo Agent route for {message_format}"
    return matches[0]


def from_gateway(route):
    return ((route.get("origin_filter") or {}).get("origin_sender") or {}).get("name") == "Gateway"


def next_steps(message_format, origin_sender):
    """The routes rustic-ai core applies to a Todo Agent message answering
    one that origin_sender sent."""
    from rustic_ai.core.messaging.core.message import AgentTag, RoutingOrigin, RoutingSlip

    blueprint = json.loads(BLUEPRINT.read_text())
    slip = RoutingSlip.model_validate(blueprint["spec"]["routes"])
    origin = RoutingOrigin(origin_sender=origin_sender, origin_topic="TODO", origin_message_format=TODO + "AddTaskRequest")
    return slip.get_next_steps(
        AgentTag(id="todo_agent", name="Todo Agent"), TODO + "TodoListAgent", "handle", origin, message_format
    )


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


class TodoGatewayRoutesTest(unittest.TestCase):
    """Requests another guild sends through the Gateway are answered back
    through it: the answers go to the gateway's topic, which returns them."""

    GATEWAY = {"id": "gateway", "name": "Gateway"}
    ORCHESTRATOR = {"id": "task_orchestrator", "name": "Task Orchestrator"}

    def test_the_gateway_listens_on_its_topic_and_returns_any_answer(self):
        blueprint = json.loads(BLUEPRINT.read_text())
        gateway = next(a for a in blueprint["spec"]["agents"] if a["name"] == "Gateway")
        self.assertIn("outbound", gateway["additional_topics"])
        self.assertEqual(gateway["properties"]["output_formats"], ["*"])

    def test_answers_to_the_gateway_go_back_to_its_topic(self):
        from rustic_ai.core.messaging.core.message import AgentTag

        for name in ("TaskChangedResponse", "ListTasksResponse", "GetTaskResponse"):
            with self.subTest(answer=name):
                steps = next_steps(TODO + name, AgentTag(**self.GATEWAY))
                topics = [step.destination.topics for step in steps if step.destination]
                self.assertIn("outbound", topics)
        errors = next_steps(ERROR_MESSAGE, AgentTag(**self.GATEWAY))
        self.assertIn("outbound", [step.destination.topics for step in errors if step.destination])

    def test_answers_to_the_orchestrator_or_the_chat_never_go_to_the_gateway(self):
        from rustic_ai.core.messaging.core.message import AgentTag

        for sender in (AgentTag(**self.ORCHESTRATOR), AgentTag(id="user_proxy", name="Alice")):
            for name in ("TaskChangedResponse", "ListTasksResponse", "GetTaskResponse"):
                with self.subTest(sender=sender.name, answer=name):
                    steps = next_steps(TODO + name, sender)
                    self.assertNotIn("outbound", [step.destination.topics for step in steps if step.destination])


class RequestSorterTest(unittest.TestCase):
    """Every message reaches the Request Sorter; a task request goes on to the orchestrator as the user's,
    and a request to carry a task out gets the reply."""

    def setUp(self):
        self.spec = json.loads(BLUEPRINT.read_text())["spec"]
        steps = self.spec["routes"]["steps"]
        self.proxy = next(r for r in steps if (r.get("agent_type") or "").endswith("UserProxyAgent"))
        [self.decision] = [r for r in steps if (r.get("agent") or {}).get("name") == "Request Sorter"]
        self.sorter = next(a for a in self.spec["agents"] if a["name"] == "Request Sorter")

    def decide(self, route, topic=None, reply=None):
        payload = route_decision("Add milk", route=route, request_id=101, asker="rohit", topic=topic, reply=reply,
                                 source="rule")
        return Jsonata(self.decision["transformer"]["handler"]).evaluate(
            {"payload": payload, "origin": {"id": PROXY_FORWARD_ID, "sender": {"id": "upa-rohit", "name": "rohit"}}})

    def test_every_message_goes_to_the_request_sorter(self):
        self.assertEqual(self.proxy["destination"]["topics"], "SCOPE")

    def test_a_task_request_reaches_the_orchestrator_as_the_users(self):
        routed = self.decide("handle", topic="ORCHESTRATE")
        self.assertEqual(routed["topics"], "ORCHESTRATE")
        self.assertEqual(routed["payload"]["messages"][0]["content"], "Add milk")
        self.assertEqual(routed["forward_header"]["on_behalf_of"]["id"], "upa-rohit")

    def test_a_request_to_carry_a_task_out_gets_the_reply(self):
        out_of_scope = next(r for r in self.sorter["properties"]["routes"] if r["name"] == "out_of_scope")
        routed = self.decide("out_of_scope", reply=out_of_scope["reply"])
        self.assertEqual(routed["topics"], "user_message_broadcast")
        self.assertEqual(routed["process_status"], "completed")
        self.assertIn("I keep your task list", routed["payload"]["choices"][0]["message"]["content"])
        self.assertNotIn("forward_header", routed)

    def test_task_commands_match_the_handle_rules(self):
        import re

        handle = next(r for r in self.sorter["properties"]["routes"] if r["name"] == "handle")
        rules = [re.compile(rule["regex"], re.IGNORECASE) for rule in handle["rules"]]
        for text in ["Add call the dentist by Friday", "Show me all my tasks", "Mark task as done",
                     "What's my next task?"]:
            self.assertTrue(any(r.search(text) for r in rules), text)
        # These may ask for a task to be carried out: the router decides.
        for text in ["Book the dentist appointment", "Send the report to my manager", "Complete my tax return",
                     "Update my resume", "Set up a call with Sam", "Push the report back two days"]:
            self.assertFalse(any(r.search(text) for r in rules), text)


if __name__ == "__main__":
    unittest.main()
