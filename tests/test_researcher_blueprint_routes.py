"""Routing tests for the Researcher app's packed blueprint: failures reach the user instead of leaving the chat waiting."""

import json
from pathlib import Path
import unittest

from jsonata import Jsonata

from blueprints import blueprint_path

BLUEPRINT_PATH = blueprint_path("ai.rustic.researcher")
BLUEPRINT = json.loads(BLUEPRINT_PATH.read_text())
ROUTES = BLUEPRINT["spec"]["routes"]["steps"]
SEARCH_ERROR = "rustic_ai.serpapi.agent.SearchError"
AGENT_ERROR = "rustic_ai.core.agents.commons.message_formats.ErrorMessage"
TEXT = "rustic_ai.core.ui_protocol.types.TextFormat"


def route(message_format, agent=None):
    matches = [r for r in ROUTES if r["message_format"] == message_format]
    if agent is not None:
        matches = [r for r in matches if r.get("agent", {}).get("name") == agent]
    (match,) = matches
    return match


def evaluate(rule, payload, sender_name):
    return Jsonata(rule["transformer"]["handler"]).evaluate(
        {
            "payload": payload,
            "sender": {"id": "agent-1", "name": sender_name},
            "topics": "source",
            "priority": 4,
            "format": rule["message_format"],
        }
    )


class ResearcherErrorRoutes(unittest.TestCase):
    def test_version_and_spec(self):
        from rustic_ai.core.guild.dsl import GuildSpec

        GuildSpec.model_validate(BLUEPRINT["spec"])

    def test_vector_agent_binds_the_embeddings_its_vector_store_needs(self):
        # Chroma's resolver injects `embeddings`; Forge only binds what an
        # agent declares, so the vector agent lists it explicitly.
        vector_agent = next(a for a in BLUEPRINT["spec"]["agents"] if a["id"] == "vector_agent")
        self.assertIn("embeddings", vector_agent["additional_dependencies"])

    def test_vector_agent_needs_are_bound_in_studio_not_at_launch(self):
        # VectorAgent uses its vector store, filesystem and text splitter at
        # guild scope, so they are bound once in Studio. rustic-app.yaml asks
        # for a synchronous filesystem and compact chunks instead
        # (test_app_blueprints checks the manifest).
        schema = BLUEPRINT["spec"]["configuration_schema"]["properties"]
        for field in ("vector_agent_vectorstore", "vector_agent_filesystem", "vector_agent_textsplitter"):
            self.assertNotIn(field, schema)
            self.assertNotIn(field, BLUEPRINT["spec"]["configuration"])

    def test_the_researchers_reply_completes_the_request(self):
        # The Researcher answers only with its final text (an answer or "No
        # results found"). Studio shows agents working until a reply is
        # completed or an error.
        rule = route(TEXT, "Researcher")
        self.assertEqual(rule["destination"]["topics"], "user_message_broadcast")
        self.assertEqual(rule["process_status"], "completed")

    def test_search_failures_are_told_to_the_user(self):
        rule = route(SEARCH_ERROR)
        self.assertEqual(rule["agent"], {"name": "Web Search"})
        self.assertEqual(rule["process_status"], "error")
        cases = {
            "captcha": "CAPTCHA",
            "timeout": "timed out",
            "search_timeout": "timed out",
            "search_unavailable": "could not be reached",
            "search_provider_error": "choose another search provider",
        }
        for code, expected in cases.items():
            out = evaluate(rule, {"id": "q1", "response": {"provider": "x", "code": code}}, "Web Search")
            self.assertEqual((out["topics"], out["format"]), ("user_message_broadcast", TEXT), code)
            self.assertIn(expected, out["payload"]["text"], code)

    def test_agent_failures_are_told_to_the_user(self):
        agents = [agent["name"] for agent in BLUEPRINT["spec"]["agents"]]
        for name in agents:
            self.assertEqual(route(AGENT_ERROR, name)["process_status"], "error", name)
        rule = route(AGENT_ERROR, "Knowledge Base")
        unavailable = evaluate(
            rule,
            {
                "agent_type": "VectorAgent",
                "error_type": "DEPENDENCY_UNAVAILABLE",
                "error_message": "Dependency 'vectorstore' could not be resolved: no embeddings",
            },
            "Knowledge Base",
        )
        self.assertEqual((unavailable["topics"], unavailable["format"]), ("user_message_broadcast", TEXT))
        self.assertIn("Knowledge Base is not set up correctly", unavailable["payload"]["text"])
        self.assertIn("no embeddings", unavailable["payload"]["text"])

        crashed = evaluate(
            rule,
            {"agent_type": "X", "error_type": "UNHANDLED_EXCEPTION", "error_message": "secret internals"},
            "ignored",
        )
        self.assertIn("Knowledge Base failed", crashed["payload"]["text"])
        self.assertNotIn("secret internals", crashed["payload"]["text"])


if __name__ == "__main__":
    unittest.main()
