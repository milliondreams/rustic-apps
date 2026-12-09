"""Contract tests for user-visible LLM failures in the apps' packed blueprints."""

import json
from pathlib import Path
import unittest

from jsonata import Jsonata

from blueprints import BLUEPRINT_DIR

LLM_AGENT = "rustic_ai.llm_agent.llm_agent.LLMAgent"
REACT_AGENT = "rustic_ai.llm_agent.react.react_agent.ReActAgent"
CONVERSATION_AGENT = "rustic_ai.uniko_agent.conversation.ConversationMemoryAgent"
DATA_ANALYST_AGENT = "rustic_ai.pandas_analyst.agent.DataAnalystAgent"
LLM_AGENT_TYPES = {LLM_AGENT, REACT_AGENT, CONVERSATION_AGENT, DATA_ANALYST_AGENT}
# The topic a G2G gateway returns answers to another guild from; a route
# there tells that guild, not the user.
GATEWAY_TOPIC = "outbound"
CHAT_ERROR = "rustic_ai.core.guild.agent_ext.depends.llm.models.ChatCompletionError"
CHAT_RESPONSE = (
    "rustic_ai.core.guild.agent_ext.depends.llm.models.ChatCompletionResponse"
)
# Versions come from each app's rustic-app.yaml; this lists which apps run LLM agents.
EXPECTED_LLM_APPS = {
    "Agenda",
    "Clipper",
    "Council",
    "Data Desk",
    "Debate Club",
    "Model Explorer",
    "PaperBanana",
    "Rustic Assistant",
    "Scholar",
    "Starter Chat",
}


def load_blueprints():
    return [
        json.loads(path.read_text()) for path in sorted(BLUEPRINT_DIR.glob("*.json"))
    ]


def matching_error_routes(agent, routes):
    """The routes that show an agent's ChatCompletionError to the user."""
    return [
        route
        for route in routes
        if route.get("message_format") == CHAT_ERROR
        and (route.get("destination") or {}).get("topics") != GATEWAY_TOPIC
        and (
            route.get("agent_type") == agent["class_name"]
            or route.get("agent", {}).get("name") == agent["name"]
            or (agent.get("id") and route.get("agent", {}).get("id") == agent["id"])
        )
    ]


def evaluate(route, payload):
    return Jsonata(route["transformer"]["handler"]).evaluate(
        {
            "payload": payload,
            "sender": {"id": "model-agent-1", "name": "Model Agent"},
            "topics": "source",
            "priority": 4,
            "format": CHAT_ERROR,
        }
    )


class BundledLlmErrorRouteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.blueprints = load_blueprints()

    def test_llm_apps_and_specs(self):
        from rustic_ai.core.guild.dsl import GuildSpec

        llm_blueprints = {
            blueprint["name"]: blueprint
            for blueprint in self.blueprints
            if any(
                agent.get("class_name") in LLM_AGENT_TYPES
                for agent in blueprint.get("spec", {}).get("agents", [])
            )
        }
        self.assertEqual(set(llm_blueprints), EXPECTED_LLM_APPS)
        for name, blueprint in llm_blueprints.items():
            GuildSpec.model_validate(blueprint["spec"])

    def test_every_static_llm_agent_has_exactly_one_error_route(self):
        for blueprint in self.blueprints:
            routes = blueprint.get("spec", {}).get("routes", {}).get("steps", [])
            for agent in blueprint.get("spec", {}).get("agents", []):
                if agent.get("class_name") not in LLM_AGENT_TYPES:
                    continue
                matches = matching_error_routes(agent, routes)
                self.assertEqual(
                    len(matches),
                    1,
                    f"{blueprint['name']} / {agent['name']} has {len(matches)} matching error routes",
                )

    def test_dynamically_created_llm_agents_have_a_class_wide_error_route(self):
        for blueprint in self.blueprints:
            routes = blueprint.get("spec", {}).get("routes", {}).get("steps", [])
            dynamic_types = {
                agent_type
                for route in routes
                for agent_type in LLM_AGENT_TYPES
                if "agent_spec" in json.dumps(route.get("transformer", {}))
                and agent_type in json.dumps(route.get("transformer", {}))
            }
            for agent_type in dynamic_types:
                self.assertTrue(
                    any(
                        route.get("agent_type") == agent_type
                        and route.get("message_format") == CHAT_ERROR
                        for route in routes
                    ),
                    f"{blueprint['name']} dynamically creates {agent_type} without a class-wide error route",
                )

    def test_all_route_expressions_compile(self):
        for blueprint in self.blueprints:
            for route in blueprint.get("spec", {}).get("routes", {}).get("steps", []):
                transformer = route.get("transformer") or {}
                expression = transformer.get("handler") or transformer.get("expression")
                if expression:
                    Jsonata(expression)

    def test_class_wide_routes_are_terminal_and_sanitize_provider_data(self):
        cases = [
            (
                401,
                "PRIVATE_PROVIDER_MESSAGE",
                {},
                "The selected provider rejected its API credentials. Update the credential or choose another model, then try again.",
            ),
            (
                403,
                "PRIVATE_PROVIDER_MESSAGE",
                {},
                "The selected provider account does not have access to this model. Update its permissions or choose another model, then try again.",
            ),
            (
                429,
                "PRIVATE_PROVIDER_MESSAGE no credits",
                {"code": "insufficient_quota"},
                "The selected provider account has no available credits. Add credits or choose another model, then try again.",
            ),
            (
                429,
                "PRIVATE_PROVIDER_MESSAGE",
                {},
                "The selected provider is temporarily rate limiting requests. Wait a moment or choose another model, then try again.",
            ),
            (
                1003,
                "PRIVATE_PROVIDER_MESSAGE",
                {},
                "The selected provider could not be reached. Check the connection and try again.",
            ),
            (
                1004,
                "PRIVATE_PROVIDER_MESSAGE",
                {},
                "The selected provider timed out. Try again or choose another model.",
            ),
            (
                500,
                "PRIVATE_PROVIDER_MESSAGE",
                {},
                "The selected model could not complete the request. Try again or choose another model.",
            ),
        ]
        class_routes = {
            route["transformer"]["handler"]: route
            for blueprint in self.blueprints
            for route in blueprint.get("spec", {}).get("routes", {}).get("steps", [])
            if route.get("agent_type") in LLM_AGENT_TYPES
            and route.get("message_format") == CHAT_ERROR
        }
        # An app may add messages of its own (Model Explorer's 402 and
        # attachment messages), but every class-wide route gives these.
        self.assertGreater(len(class_routes), 0)
        for route in class_routes.values():
            self.assert_route_sanitizes(route, cases)

    def assert_route_sanitizes(self, route, cases):
        self.assertEqual(route.get("process_status"), "error")

        for status_code, provider_message, body, expected_message in cases:
            result = evaluate(
                route,
                {
                    "status_code": status_code,
                    "message": provider_message,
                    "response": "PRIVATE_PROVIDER_RESPONSE",
                    "model": "provider/model",
                    "request_messages": [
                        {"role": "user", "content": "PRIVATE_USER_PROMPT"}
                    ],
                    "body": {**body, "secret": "PRIVATE_BODY"},
                },
            )
            self.assertEqual(result["topics"], "user_message_broadcast")
            self.assertEqual(result["format"], CHAT_RESPONSE)
            self.assertEqual(
                result["payload"]["choices"][0]["message"]["content"], expected_message
            )
            serialized = json.dumps(result)
            for private_value in (
                "PRIVATE_PROVIDER_MESSAGE",
                "PRIVATE_PROVIDER_RESPONSE",
                "PRIVATE_USER_PROMPT",
                "PRIVATE_BODY",
            ):
                self.assertNotIn(private_value, serialized)


if __name__ == "__main__":
    unittest.main()
