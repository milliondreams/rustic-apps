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
RESEARCH_UPDATES = "rustic_ai.research_manager.agent.ResearchUpdates"
SERP_RESULTS = "rustic_ai.serpapi.agent.SERPResults"
INGEST = "rustic_ai.core.agents.indexing.vector_agent.IngestDocuments"
VECTOR_SEARCH = "rustic_ai.core.agents.indexing.vector_agent.VectorSearchQuery"


def route(message_format, agent=None):
    matches = [r for r in ROUTES if r["message_format"] == message_format]
    if agent is not None:
        matches = [r for r in matches if r.get("agent", {}).get("name") == agent]
    (match,) = matches
    return match


def evaluate(rule, payload, sender_name, origin_format=None):
    data = {
        "payload": payload,
        "sender": {"id": "agent-1", "name": sender_name},
        "topics": "source",
        "priority": 4,
        "format": rule["message_format"],
    }
    if origin_format is not None:
        data["origin"] = {"format": origin_format, "payload": {}}
    return Jsonata(rule["transformer"]["handler"]).evaluate(data)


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



class ResearcherProgressAndPerPageErrors(unittest.TestCase):
    """Scout fixes 4 and 6: per-page failures stay quiet, progress reaches the chat."""

    def test_a_per_page_web_reader_error_shows_nothing(self):
        rule = route(AGENT_ERROR, "Web Reader")
        for error_type in ("HTTP_ERROR_404", "HTTP_ERROR_503", "TIMEOUT_ERROR", "SCRAPE_ERROR", "SCRAPE_ENTRY_ERROR"):
            out = evaluate(rule, {"agent_type": "X", "error_type": error_type, "error_message": "x"}, "Web Reader")
            self.assertIsNone(out, error_type)

    def test_a_web_reader_failure_of_the_whole_scrape_is_told(self):
        rule = route(AGENT_ERROR, "Web Reader")
        out = evaluate(rule, {"agent_type": "X", "error_type": "UNHANDLED_EXCEPTION", "error_message": "x"}, "Web Reader")
        self.assertEqual((out["topics"], out["format"]), ("user_message_broadcast", TEXT))
        self.assertIn("Web Reader failed", out["payload"]["text"])
        unavailable = evaluate(
            rule, {"agent_type": "X", "error_type": "DEPENDENCY_UNAVAILABLE", "error_message": "no fs"}, "Web Reader"
        )
        self.assertIn("Web Reader is not set up correctly", unavailable["payload"]["text"])

    def test_an_ingest_error_shows_nothing_and_a_search_error_is_told(self):
        rule = route(AGENT_ERROR, "Knowledge Base")
        error = {"agent_type": "X", "error_type": "UNHANDLED_EXCEPTION", "error_message": "x"}
        self.assertIsNone(evaluate(rule, error, "Knowledge Base", origin_format=INGEST))
        out = evaluate(rule, error, "Knowledge Base", origin_format=VECTOR_SEARCH)
        self.assertEqual((out["topics"], out["format"]), ("user_message_broadcast", TEXT))
        self.assertIn("Knowledge Base failed", out["payload"]["text"])

    def test_the_search_update_reaches_the_chat_and_the_others_do_not(self):
        rule = route(RESEARCH_UPDATES, "Researcher")
        self.assertEqual(rule["route_times"], -1)
        self.assertEqual(rule["process_status"], "running")
        out = evaluate(rule, {"id": "q1", "query": "q", "update": "Searching the web"}, "Researcher")
        self.assertEqual((out["topics"], out["format"]), ("user_message_broadcast", TEXT))
        self.assertEqual(out["payload"]["text"], "Searching the web…")
        for update in ("Generating response", "Scraping completed", "Searching the pages read", "No results found"):
            self.assertIsNone(evaluate(rule, {"id": "q1", "query": "q", "update": update}, "Researcher"), update)

    def test_the_page_count_reaches_the_chat_beside_the_route_to_the_web_reader(self):
        rules = [r for r in ROUTES if r["message_format"] == SERP_RESULTS]
        self.assertEqual(len(rules), 2)
        self.assertIn("rustic_ai.playwright.agent.WebScrapingRequest", json.dumps(rules))
        (count,) = [r for r in rules if r["transformer"].get("style") == "content_based_router"]
        self.assertEqual(count["process_status"], "running")
        links = [{"url": f"https://e.org/{i}"} for i in range(3)]
        payload = {"engine": "google", "query": "q", "count": 3, "id": "q1", "results": links}
        out = evaluate(count, payload, "Web Search")
        self.assertEqual((out["topics"], out["format"]), ("user_message_broadcast", TEXT))
        self.assertEqual(out["payload"]["text"], "Reading 3 pages…")
        one = evaluate(count, payload | {"count": 1, "results": links[:1]}, "Web Search")
        self.assertEqual(one["payload"]["text"], "Reading 1 page…")
        self.assertIsNone(evaluate(count, payload | {"count": 0, "results": []}, "Web Search"))


class ResearcherLaunchForm(unittest.TestCase):
    """Scout fixes 8 and 10: the Researcher's model is chosen per chat; the search field says what it needs."""

    SCHEMA = BLUEPRINT["spec"]["configuration_schema"]

    def test_the_researcher_model_is_an_agent_dependency_listed_first(self):
        fields = list(self.SCHEMA["properties"])
        self.assertEqual(fields[0], "research_manager_llm")
        field = self.SCHEMA["properties"]["research_manager_llm"]
        self.assertEqual(field["title"], "Researcher model")
        profile = field["x-rustic-profile"]
        self.assertEqual(profile["filters"]["capabilities"], ["chat"])
        self.assertEqual(
            profile["target"], {"kind": "agent_dependency", "agent_id": "research_manager", "dependency_key": "llm"}
        )
        self.assertNotIn("research_manager_llm", self.SCHEMA.get("required", []))
        self.assertNotIn("research_manager_llm", BLUEPRINT["spec"]["configuration"])

    def test_the_researcher_section_comes_first(self):
        layout = self.SCHEMA["x-rustic-layout"]
        self.assertEqual(layout["order"][0], "research_manager")
        titles = {section["id"]: section["title"] for section in layout["sections"]}
        self.assertEqual(titles["research_manager"], "Researcher")

    def test_the_search_field_says_the_browser_may_ask_for_a_captcha(self):
        description = self.SCHEMA["properties"]["serp_agent_search"]["description"]
        self.assertIn("opens Chrome", description)
        self.assertIn("CAPTCHA", description)


if __name__ == "__main__":
    unittest.main()
