"""Tests for the LLM Council app's launch prompts and display routes, against its packed blueprint."""

import json
from pathlib import Path
import unittest

from jsonata import Jsonata

from blueprints import blueprint_path

BLUEPRINT = json.loads(
    blueprint_path("ai.rustic.llm-council").read_text()
)
SPEC = BLUEPRINT["spec"]
SCHEMA = SPEC["configuration_schema"]
AGENTS = {agent["id"]: agent for agent in SPEC["agents"]}
CHAT_RESPONSE = "rustic_ai.core.guild.agent_ext.depends.llm.models.ChatCompletionResponse"
PROMPT_FIELDS = {
    "council_member_1": "council_member_1_system_prompt",
    "council_member_2": "council_member_2_system_prompt",
    "council_member_3": "council_member_3_system_prompt",
    "chairman": "chairman_system_prompt",
}


def display_route(predicate):
    matches = [
        route
        for route in SPEC["routes"]["steps"]
        if route.get("message_format") == CHAT_RESPONSE and predicate(route)
    ]
    assert len(matches) == 1, f"expected one route, got {len(matches)}"
    return matches[0]


def evaluate(route, content):
    return Jsonata(route["transformer"]["handler"]).evaluate(
        {
            "payload": {"choices": [{"message": {"content": content}}]},
            "origin": {"sender": {"id": "upa-rohit", "name": "rohit"}},
        }
    )


class LlmCouncilBlueprintTest(unittest.TestCase):
    def test_every_agent_prompt_is_an_advanced_multiline_launch_field(self):
        for agent_id, field in PROMPT_FIELDS.items():
            prop = SCHEMA["properties"][field]
            self.assertIn(field, SCHEMA["required"])
            self.assertEqual(prop["type"], "string")
            self.assertEqual(prop["minLength"], 1)
            self.assertTrue(prop["title"].endswith("instructions"))
            self.assertEqual(prop["x-rustic-field"], {"advanced": True, "multiline": True})
            self.assertEqual(prop["default"], SPEC["configuration"][field])
            self.assertEqual(
                AGENTS[agent_id]["properties"]["default_system_prompt"], "{{" + field + "}}"
            )

    def test_members_are_named_at_launch(self):
        from rustic_ai.core.guild.builders import _render_json_template

        schema = SPEC["configuration_schema"]
        names = {1: "Analyst", 2: "Skeptic", 3: "Explorer"}
        for n, name in names.items():
            field = f"council_member_{n}_name"
            self.assertIn(field, schema["required"])
            self.assertEqual(schema["properties"][field]["default"], name)
            self.assertEqual(SPEC["configuration"][field], name)
        agents = json.loads(_render_json_template(
            json.dumps(SPEC["agents"]), dict(SPEC["configuration"], council_member_2_name="Devil's Advocate")))
        by_id = {agent["id"]: agent["name"] for agent in agents}
        self.assertEqual([by_id[f"council_member_{n}"] for n in names], ["Analyst", "Devil's Advocate", "Explorer"])

    def test_an_edited_prompt_reaches_its_agent(self):
        from rustic_ai.core.guild.builders import _render_json_template

        configuration = dict(SPEC["configuration"])
        edited = configuration["council_member_1_system_prompt"] + '\nAlways answer in "one" sentence.'
        configuration["council_member_1_system_prompt"] = edited
        agents = json.loads(_render_json_template(json.dumps(SPEC["agents"]), configuration))
        by_id = {agent["id"]: agent for agent in agents}
        self.assertEqual(by_id["council_member_1"]["properties"]["default_system_prompt"], edited)
        self.assertEqual(
            by_id["chairman"]["properties"]["default_system_prompt"],
            SPEC["configuration"]["chairman_system_prompt"],
        )

    def test_member_answers_are_shown_without_a_broken_label(self):
        route = display_route(
            lambda r: (r.get("origin_filter") or {}).get("origin_topic") == "COUNCIL_OPINION"
            and "user_message_broadcast" in r["transformer"]["handler"]
        )
        result = evaluate(route, "Use PostgreSQL.")
        self.assertEqual(result["topics"], "user_message_broadcast")
        self.assertEqual(result["payload"]["choices"][0]["message"]["content"], "Use PostgreSQL.")

    def test_the_final_answer_has_a_heading_and_no_stray_rule(self):
        route = display_route(lambda r: (r.get("agent") or {}).get("name") == "The Chair")
        content = evaluate(route, "Verdict: PostgreSQL.")["payload"]["choices"][0]["message"]["content"]
        self.assertTrue(content.startswith("## Final Response from the Chair\n\n"))
        self.assertNotIn("---", content)


if __name__ == "__main__":
    unittest.main()


STEPS = SPEC["routes"]["steps"]
CHAT_REQUEST = "rustic_ai.core.guild.agent_ext.depends.llm.models.ChatCompletionRequest"
AGGREGATED = "rustic_ai.core.agents.eip.aggregating_agent.AggregatedMessages"


def step(predicate):
    matches = [route for route in STEPS if predicate(route)]
    assert len(matches) == 1, f"expected one route, got {len(matches)}"
    return matches[0]


def run(route, data):
    return Jsonata(route["transformer"]["handler"]).evaluate(data)


def answer(text, correlation_id, query):
    return {
        "data": {
            "choices": [{"message": {"content": text}}],
            "correlation_id": correlation_id,
            "council_query": query,
        }
    }


class LlmCouncilRequestIsolationTest(unittest.TestCase):
    """Each question carries its own query, ID and answers, so later or overlapping
    questions are aggregated on their own instead of under one shared ID."""

    def test_no_route_keeps_a_request_in_shared_guild_state(self):
        for route in STEPS:
            self.assertIsNone(route.get("guild_state_update"))
            handler = (route.get("transformer") or {}).get("handler") or ""
            self.assertNotIn("$.guild_state", handler)

    def test_the_question_and_its_id_travel_with_the_request(self):
        route = step(lambda r: (r.get("agent_type") or "").endswith("UserProxyAgent"))
        first = run(route, {"payload": {"messages": [{"content": [{"text": "ALPHA"}]}]}, "origin": {"id": 101}})
        second = run(route, {"payload": {"messages": [{"content": [{"text": "BETA"}]}]}, "origin": {"id": 202}})
        self.assertEqual(first["context"], {"council_query": "ALPHA", "council_correlation_id": "101"})
        self.assertEqual(second["context"]["council_correlation_id"], "202")

    def test_each_answer_is_aggregated_under_its_own_question(self):
        route = step(
            lambda r: (r.get("origin_filter") or {}).get("origin_topic") == "COUNCIL_OPINION"
            and "AGGREGATE_OPINIONS" in r["transformer"]["handler"]
        )
        result = run(
            route,
            {
                "payload": {"choices": [{"message": {"content": "Paris"}}]},
                "context": {"council_query": "ALPHA", "council_correlation_id": "101"},
            },
        )
        self.assertEqual(result["payload"]["correlation_id"], "101")
        self.assertEqual(result["payload"]["council_query"], "ALPHA")

    def test_reviews_and_the_final_answer_use_that_question_only(self):
        opinions = [answer(f"ALPHA answer {n}", "101", "ALPHA") for n in (1, 2, 3)]
        to_review = step(
            lambda r: (r.get("agent") or {}).get("name") == "Opinion Aggregator"
            and r.get("message_format") == AGGREGATED
        )
        review = run(to_review, {"payload": {"correlation_id": "101", "messages": opinions}})
        self.assertIn("Original Query: ALPHA", review["payload"]["messages"][0]["content"][0]["text"])
        self.assertEqual(review["context"]["council_correlation_id"], "101")
        self.assertEqual(review["context"]["council_opinions"], opinions)

        reviewed = step(
            lambda r: (r.get("origin_filter") or {}).get("origin_topic") == "COUNCIL_REVIEW"
        )
        one_review = run(
            reviewed,
            {"payload": {"choices": [{"message": {"content": "1. Response_1"}}]}, "context": review["context"]},
        )
        self.assertEqual(one_review["payload"]["correlation_id"], "101")

        to_chairman = step(
            lambda r: (r.get("agent") or {}).get("name") == "Review Aggregator"
            and r.get("message_format") == AGGREGATED
        )
        reviews = [{"data": one_review["payload"]} for _ in range(3)]
        prompt = run(to_chairman, {"payload": {"correlation_id": "101", "messages": reviews}})
        text = prompt["payload"]["messages"][0]["content"][0]["text"]
        self.assertIn("Original Query: ALPHA", text)
        self.assertIn("ALPHA answer 3", text)
        self.assertNotIn("BETA", text)
