"""Executable routing tests for the Uniko Research app's packed blueprint (apps/uniko-research)."""

import copy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jsonata import Jsonata

from blueprints import CHAT_REQUEST, PROXY_FORWARD_ID, blueprint_path, load_package_file, route_decision

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"

BLUEPRINT_PATH = blueprint_path("ai.rustic.uniko-research")
RAW_BLUEPRINT = json.loads(BLUEPRINT_PATH.read_text())
# Forge renders ordinary launch configuration before GuildSpec validation.
BLUEPRINT = json.loads(BLUEPRINT_PATH.read_text().replace("{{max_research_attempts}}", "3"))
ROUTES = BLUEPRINT["spec"]["routes"]["steps"]
RESEARCH_REQUEST = "rustic_ai.showcase.uniko_research.ResearchRequest"
RESEARCH_RESULTS = "rustic_ai.showcase.uniko_research.ResearchResults"


def routes_for(agent, suffix):
    return [r for r in ROUTES if r.get("agent", {}).get("name") == agent and r["message_format"].endswith(suffix)]


def route_for(agent, suffix, contains=None):
    matches = routes_for(agent, suffix)
    if contains:
        matches = [r for r in matches if contains in r.get("transformer", {}).get("handler", "")]
    if len(matches) != 1:
        raise AssertionError(f"Expected one {agent} {suffix} route containing {contains!r}; got {len(matches)}")
    return matches[0]


def evaluate(route, payload, context=None, state=None, origin=None):
    data = {"payload": payload, "context": context or {}, "guild_state": state or {},
            "origin": origin or {}, "topics": "source", "priority": 4, "format": route["message_format"]}
    transformer = route.get("transformer")
    result = Jsonata(transformer["handler"]).evaluate(data) if transformer else {}
    if result is None:
        return None
    routed = {**data, **result}
    if route.get("destination"):
        routed["topics"] = route["destination"]["topics"]
    if route.get("process_status"):
        routed["process_status"] = route["process_status"]
    return routed


def outputs(agent, suffix, payload, context=None, state=None, origin=None):
    return [out for route in routes_for(agent, suffix)
            if (out := evaluate(route, payload, context, state, origin)) is not None]


def merge_patch(target, patch):
    for key, value in (patch or {}).items():
        if value is None:
            target.pop(key, None)
        elif isinstance(value, dict):
            if not isinstance(target.get(key), dict):
                target[key] = {}
            merge_patch(target[key], value)
        else:
            target[key] = value


def update_state(route, routed, state):
    if route.get("guild_state_update"):
        data = {**routed, "guild_state": copy.deepcopy(state), "untransformed": routed}
        merge_patch(state, Jsonata(route["guild_state_update"]["state_update"]).evaluate(data))


# Every message goes to the Request Sorter, and its decision's route does what the user proxy's did.
DECISION = route_for("Request Sorter", ".RouteDecision")
PROXY = {"id": "upa-alice", "name": "alice"}


def decision(text, user="user_socket:alice", attachments=None, message_id=123456, route="research", reply=None):
    return route_decision([{"type": "text", "text": text}] + (attachments or []), route=route,
                          request_id=message_id, asker=user.removeprefix("user_socket:"), reply=reply,
                          topic=None if reply else "question_context", source="rule" if reply else "router")


def intake(text, state=None, user="user_socket:alice", attachments=None, message_id=123456):
    """The research branch of the decision route, for a request the user proxy forwarded (id 999)."""
    return evaluate(DECISION, decision(text, user, attachments, message_id), state=state,
                    origin={"id": PROXY_FORWARD_ID, "sender": PROXY, "format": CHAT_REQUEST})


def relayed(routed):
    """Pass a corrective retry through the Retry Relay, as the guild does.

    rustic-ai core never delivers a message back to its sender, so agents send their own retries to the
    relay, which returns them to the topic named in the context."""
    if not routed or routed.get("topics") != "research_retry":
        return routed
    forwarded = evaluate(route_for("Retry Relay", ".ChatCompletionRequest"), routed["payload"], routed["context"])
    forwarded["format"] = routed["format"]
    return forwarded


def split(routed):
    """Fan a splitter request out, as the Search Dispatcher does: one message per item of its list."""
    assert routed["topics"] == "splitter_agent", routed["topics"]
    route = route_for("Search Dispatcher", "generic_json")
    return [evaluate(route, item, routed["context"]) for item in routed["payload"]["queries"]]


def context_result(result, context, state=None, finish="stop"):
    raw = result if isinstance(result, str) else json.dumps(result)
    return relayed(evaluate(route_for("Question Interpreter", ".ChatCompletionResponse"),
                            {"choices": [{"message": {"content": raw}, "finish_reason": finish}]}, context, state))


def resolved(question="What are the uses of quantum entanglement?", summary="Discussing quantum entanglement."):
    return {"status": "resolved", "resolved_query": question, "context_summary": summary,
            "clarification_question": ""}


def research_context(**overrides):
    context = {"original_query": "What is entanglement?", "resolved_query": "What is entanglement?",
               "context_summary": "The user asked about quantum entanglement.",
               "memory_lookup": "What is entanglement?", "current_id": 7,
               "conversation_user": "user_socket:alice", "request_id": "request-7",
               "workflow_kind": "interactive_research", "search_attempt": 0,
               "max_search_attempts": 3, "previous_queries": [], "supported_findings": [],
               "evidence_gaps": []}
    context.update(overrides)
    return context


def recall_items(*contents, score=0.9):
    return [{"node_id": i + 1, "kind": "Chunk", "score": score, "content": content,
             "source_id": f"https://example.com/{i}"} for i, content in enumerate(contents)]


def synthesis_result(status="answered", answer="Supported answer.", findings=None, gaps=None):
    return {"status": status, "answer": answer, "supported_findings": findings or [], "evidence_gaps": gaps or []}


def chat_payload(value, finish="stop"):
    content = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return {"choices": [{"message": {"content": content}, "finish_reason": finish}]}


class ResearchBlueprintContractTest(unittest.TestCase):
    def test_blueprint_version_configuration_and_all_expressions_validate(self):
        from rustic_ai.core.guild.dsl import GuildSpec
        properties = RAW_BLUEPRINT["spec"]["configuration_schema"]["properties"]
        self.assertNotIn("default", properties["memory_agent_uniko"])
        retry = RAW_BLUEPRINT["spec"]["configuration_schema"]["properties"]["max_research_attempts"]
        self.assertEqual((retry["default"], retry["minimum"], retry["maximum"]), (3, 1, 5))
        self.assertNotIn("x-rustic-profile", retry)
        GuildSpec.model_validate(copy.deepcopy(BLUEPRINT["spec"]))
        for route in ROUTES:
            if route.get("transformer", {}).get("handler"):
                Jsonata(route["transformer"]["handler"])
            if route.get("guild_state_update"):
                Jsonata(route["guild_state_update"]["state_update"])

    def test_intake_builds_interactive_request_contract(self):
        request = intake("What is quantum entanglement?")
        self.assertEqual(request["topics"], "question_context")
        self.assertEqual(request["context"]["request_id"], "123456")
        self.assertEqual(request["context"]["workflow_kind"], "interactive_research")
        self.assertEqual(request["context"]["search_attempt"], 0)
        self.assertEqual(request["context"]["max_search_attempts"], 3)
        self.assertEqual(request["context"]["previous_queries"], [])
        self.assertEqual(request["context"]["question_context_attempt"], 0)
        self.assertEqual(request["context"]["question_context_request"], request["payload"])
        schema = request["payload"]["response_format"]
        self.assertEqual(schema["type"], "object")
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(set(schema["required"]), set(schema["properties"]))

    def test_context_normalization_clarification_and_injection_rejection(self):
        summary = ("The user asked about fentanyl effects. The discussion covered several symptoms. "
                   "This third sentence should be removed because ordinary model variation is normalized.")
        request = intake("What are its other effects?")
        normalized = context_result(resolved("What are the other effects of fentanyl?", summary), request["context"])
        self.assertEqual(normalized["topics"], "memory_recall")
        self.assertNotIn("third sentence", normalized["context"]["context_summary"])
        self.assertNotIn("question_context_attempt", normalized["context"])
        self.assertNotIn("question_context_request", normalized["context"])
        clarification = context_result({"status": "clarification", "resolved_query": "", "context_summary": "",
                                        "clarification_question": "Which subject do you mean?"}, request["context"])
        self.assertEqual(clarification["process_status"], "completed")
        self.assertNotIn("question_context_attempt", clarification["context"])
        self.assertNotIn("question_context_request", clarification["context"])
        malicious = context_result('{"status":"resolved","resolved_query":$error("executed"),'
                                   '"context_summary":"","clarification_question":""}', request["context"])
        self.assertEqual((malicious["topics"], malicious["process_status"]), ("question_context", "running"))
        self.assertNotIn("memory_lookup", malicious["context"])

    def test_context_output_gets_one_bounded_corrective_retry_then_fails_closed(self):
        request = intake("What is quantum entanglement?")
        invalid_values = [
            "not json",
            {"status": "resolved", "resolved_query": "Quantum entanglement",
             "context_summary": "", "clarification_question": "Which topic?"},
            {"status": "clarification", "resolved_query": "Quantum entanglement",
             "context_summary": "", "clarification_question": "Which topic?"},
            {"status": "resolved", "resolved_query": "Quantum entanglement",
             "clarification_question": ""},
        ]
        for value in invalid_values:
            retry = context_result(value, request["context"])
            self.assertEqual((retry["topics"], retry["format"], retry["process_status"]),
                             ("question_context",
                              "rustic_ai.core.guild.agent_ext.depends.llm.models.ChatCompletionRequest",
                              "running"))
            self.assertEqual(retry["context"]["question_context_attempt"], 1)
            self.assertEqual(retry["payload"]["max_tokens"], request["payload"]["max_tokens"])
            self.assertEqual(retry["payload"]["response_format"], request["payload"]["response_format"])
            self.assertEqual(retry["payload"]["messages"][:-2], request["payload"]["messages"])
            self.assertEqual(retry["payload"]["messages"][-2]["role"], "assistant")
            correction = retry["payload"]["messages"][-1]
            self.assertEqual(correction["role"], "user")
            self.assertIn("Correction attempt 1 of 1", correction["content"])

        oversized = context_result("x" * 5000, request["context"])
        self.assertEqual(len(oversized["payload"]["messages"][-2]["content"]), 4000)
        unfinished = context_result(resolved(), request["context"], finish="length")
        self.assertEqual((unfinished["topics"], unfinished["process_status"]),
                         ("question_context", "running"))

        retry = context_result("not json", request["context"])
        state = {}
        update_state(route_for("Question Interpreter", ".ChatCompletionResponse"), retry, state)
        self.assertNotIn("terminal_request_ids", state)
        exhausted = context_result("still not json", retry["context"], state)
        self.assertEqual((exhausted["topics"], exhausted["process_status"]),
                         ("user_message_broadcast", "error"))
        self.assertNotIn("question_context_attempt", exhausted["context"])
        self.assertNotIn("question_context_request", exhausted["context"])
        self.assertNotIn("memory_lookup", exhausted["context"])

    def test_context_retry_can_recover_and_late_responses_are_suppressed(self):
        request = intake("What is quantum entanglement?")
        retry = context_result("not json", request["context"])
        recovered = context_result(resolved("What is quantum entanglement?", ""), retry["context"])
        self.assertEqual((recovered["topics"], recovered["process_status"]), ("memory_recall", "running"))
        self.assertNotIn("question_context_attempt", recovered["context"])
        clarified = context_result({"status": "clarification", "resolved_query": "", "context_summary": "",
                                    "clarification_question": "Which interpretation do you mean?"},
                                   retry["context"])
        self.assertEqual((clarified["topics"], clarified["process_status"]),
                         ("user_message_broadcast", "completed"))
        terminal_state = {"terminal_request_ids": [request["context"]["request_id"]]}
        late = context_result(resolved(), retry["context"], terminal_state)
        self.assertIsNone(late)

        provider_error = evaluate(route_for("Question Interpreter", ".ChatCompletionError"),
                                  {"message": "PRIVATE"}, retry["context"])
        self.assertEqual((provider_error["topics"], provider_error["process_status"]),
                         ("user_message_broadcast", "error"))
        self.assertNotIn("question_context_attempt", provider_error["context"])
        self.assertNotIn("question_context_request", provider_error["context"])
        self.assertNotIn("PRIVATE", json.dumps(provider_error["payload"]))
        late_error = evaluate(route_for("Question Interpreter", ".ChatCompletionError"),
                              {"message": "PRIVATE"}, retry["context"], terminal_state)
        self.assertIsNone(late_error)

    def test_direct_file_url_and_gateway_entry_paths_remain_distinct(self):
        url = intake("Summarize https://example.com/article")
        self.assertEqual((url["topics"], url["context"]["workflow_kind"]), ("playwright_agent", "direct_source"))
        file_request = intake("Summarize this file", attachments=[
            {"type": "file_url", "file_url": {"url": "https://example.com/doc.pdf"}}])
        self.assertEqual((file_request["topics"], file_request["context"]["workflow_kind"]),
                         ("splitter_agent", "direct_source"))
        gateway = route_for("Research Gateway", ".ResearchRequest", "gateway_research")
        request = evaluate(gateway, {"topic": "Research solar cells", "correlation_id": "external"})
        self.assertEqual((request["topics"], request["payload"]["query"]),
                         ("memory_recall", "Research solar cells"))
        self.assertEqual((request["context"]["workflow_kind"], request["context"]["max_search_attempts"]),
                         ("gateway_research", 1))


class EvidenceRecoveryStateMachineTest(unittest.TestCase):
    def recall_outputs(self, items, context=None, state=None):
        return outputs("Knowledge Base", ".RecallResponse", {"items": items}, context or research_context(), state or {})

    def synthesis_outputs(self, result, context=None, state=None, finish="stop", origin=None):
        return [relayed(out) for out in outputs(
            "Research Analyst", ".ChatCompletionResponse", chat_payload(result, finish),
            context or research_context(research_phase="evidence_review"), state or {}, origin)]

    def test_evidence_numbers_each_source_and_leaves_out_internal_ids(self):
        page, paper = "https://example.com/page", "https://example.com/paper"
        items = [{**item, "node_id": 726, "revision_id": "b2fbc55e", "source_id": source}
                 for item, source in zip(recall_items("One", "Two", "Three"), [page, paper, page])]
        for context in [research_context(), research_context(research_phase="post_research", search_attempt=1),
                        research_context(workflow_kind="gateway_research"),
                        research_context(workflow_kind="direct_source")]:
            [request] = [r for r in self.recall_outputs(items, context) if r["topics"] == "synthesis_agent"]
            prompt = request["payload"]["messages"][0]["content"]
            evidence, _ = json.JSONDecoder().raw_decode(prompt, prompt.index("["))
            self.assertEqual(evidence, [{"source": 1, "source_id": page, "content": "One"},
                                        {"source": 2, "source_id": paper, "content": "Two"},
                                        {"source": 1, "source_id": page, "content": "Three"}])
            self.assertEqual(request["context"]["evidence_sources"], [page, paper])
        [request] = self.recall_outputs(items[:1])
        self.assertEqual(request["context"]["evidence_sources"], [page])

    def test_citation_numbers_become_links_to_their_sources(self):
        sources = ["https://example.com/a_(b)", "https://example.org/c", "file:report.pdf"]
        cited = ("One [1]. Both [1, 2]. File [3]. Stray [9]. Mixed [2, 13657408]. "
                 "Nested [[1]] and [[1], [2]]. Linked [[2]](https://example.org/c).")
        linked = ("One [[1]](https://example.com/a_%28b%29). Both [[1]](https://example.com/a_%28b%29), "
                  "[[2]](https://example.org/c). File [report.pdf]. Stray. Mixed [[2]](https://example.org/c). "
                  "Nested [[1]](https://example.com/a_%28b%29) and [[1]](https://example.com/a_%28b%29), "
                  "[[2]](https://example.org/c). Linked [[2]](https://example.org/c).")
        for workflow in ["interactive_research", "direct_source"]:
            context = research_context(workflow_kind=workflow, research_phase="evidence_review",
                                       evidence_sources=sources)
            answers = [r["payload"]["choices"][0]["message"]["content"]
                       for r in self.synthesis_outputs(synthesis_result(answer=cited), context)
                       if r["topics"] == "user_message_broadcast"]
            self.assertEqual(answers, [linked])
        [result] = [r for r in self.synthesis_outputs(synthesis_result(answer=cited), research_context(
            workflow_kind="gateway_research", research_phase="evidence_review", correlation_id="c",
            evidence_sources=sources)) if r["format"] == RESEARCH_RESULTS]
        self.assertEqual(result["payload"]["answer"], linked)

    def test_a_draft_and_its_findings_keep_their_links_through_the_next_search(self):
        context = research_context(research_phase="evidence_review", evidence_sources=["https://example.com/a"])
        [query] = [r for r in self.synthesis_outputs(synthesis_result(
            "insufficient_evidence", "Draft [1].", ["Finding [1]."], ["A gap."]), context)
            if r["topics"] == "query_agent"]
        self.assertEqual(query["context"]["draft_answer"], "Draft [[1]](https://example.com/a).")
        self.assertEqual(query["context"]["supported_findings"], ["Finding [[1]](https://example.com/a)."])

    def test_initial_candidates_go_to_evidence_review_without_terminal_state(self):
        results = self.recall_outputs(recall_items("First fact", "Second fact"))
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["topics"], "synthesis_agent")
        prompt = results[0]["payload"]["messages"][0]["content"]
        for text in ["First fact", "Second fact", "source_id", "Original Question"]:
            self.assertIn(text, prompt)
        self.assertEqual(results[0]["context"]["research_phase"], "evidence_review")
        self.assertEqual(results[0]["context"]["synthesis_attempt"], 0)
        self.assertNotIn("synthesis_request", results[0]["context"])

    def test_empty_or_low_score_initial_recall_starts_search_and_progress(self):
        for items in [[], recall_items("Weak match", score=0.01)]:
            results = self.recall_outputs(items)
            self.assertEqual({r["topics"] for r in results}, {"query_agent", "user_message_broadcast"})
            query = next(r for r in results if r["topics"] == "query_agent")
            progress = next(r for r in results if r["topics"] == "user_message_broadcast")
            self.assertEqual(query["context"]["search_attempt"], 1)
            self.assertEqual(progress["process_status"], "running")
            self.assertIn("attempt 1 of 3", progress["payload"]["choices"][0]["message"]["content"])

    def test_query_result_is_fresh_and_attempt_qualified(self):
        route = route_for("Search Planner", ".ChatCompletionResponse")
        context = research_context(search_attempt=2, previous_queries=["old query one", "old query two"])
        result = evaluate(route, chat_payload({"strategy": "Use clinical literature.",
                                               "queries": ["new query one", "new query two"]}), context)
        self.assertEqual(result["topics"], "splitter_agent")
        self.assertEqual(result["context"]["research_run_id"], "request-7:research:2")
        self.assertEqual([q["search_query"]["id"] for q in result["payload"]["queries"]],
                         ["request-7:research:2:batch:0", "request-7:research:2:batch:1"])
        splitter = route_for("Search Dispatcher", "generic_json")
        search = evaluate(splitter, result["payload"]["queries"][0], result["context"])
        self.assertEqual((search["topics"], search["format"]),
                         ("serp_agent", "rustic_ai.serpapi.agent.SERPQuery"))
        self.assertEqual(search["context"]["search_batch_id"],
                         "request-7:research:2:batch:0")
        self.assertEqual(len(result["context"]["previous_queries"]), 4)
        self.assertEqual(result["context"]["attempt_queries"], ["new query one", "new query two"])
        self.assertEqual({q["search_query"]["num"] for q in result["payload"]["queries"]}, {3})

    def test_a_repeated_query_gets_one_correction_naming_it(self):
        route = route_for("Search Planner", ".ChatCompletionResponse")
        context = research_context(search_attempt=2, previous_queries=["old query one", "old query two"])
        request = {"messages": [{"role": "user", "content": "Research Question: x"}], "max_tokens": 2048,
                   "response_format": {"type": "object"}}
        repeated = relayed(evaluate(route, chat_payload({"strategy": "Repeat.", "queries": ["OLD QUERY ONE", "new query"]}),
                                    context, origin={"payload": request}))
        self.assertEqual((repeated["topics"], repeated["process_status"]), ("query_agent", "running"))
        self.assertEqual(repeated["payload"]["messages"][:1], request["messages"])
        self.assertIn("OLD QUERY ONE", repeated["payload"]["messages"][-1]["content"])
        self.assertEqual(repeated["payload"]["max_tokens"], 2048)
        self.assertEqual(repeated["context"]["query_attempt"], 1)
        fixed = evaluate(route, chat_payload({"strategy": "New.", "queries": ["fresh one", "fresh two"]}),
                         repeated["context"])
        self.assertEqual(fixed["topics"], "splitter_agent")
        self.assertNotIn("query_attempt", fixed["context"])
        self.assertNotIn("query_request", fixed["context"])
        failed = evaluate(route, chat_payload("still not json"), repeated["context"])
        self.assertEqual((failed["topics"], failed["process_status"]), ("user_message_broadcast", "error"))
        self.assertIn("Search Planner", failed["payload"]["choices"][0]["message"]["content"])
        gateway = evaluate(route, chat_payload("still not json"),
                           {**repeated["context"], "workflow_kind": "gateway_research", "correlation_id": "ext"})
        self.assertEqual((gateway["topics"], gateway["format"], gateway["payload"]["success"]),
                         ("outbound", RESEARCH_RESULTS, False))

    def test_post_search_empty_recall_retries_then_exhausts(self):
        first = research_context(research_phase="post_research", search_attempt=1, previous_queries=["a", "b"])
        retry = self.recall_outputs([], first)
        self.assertEqual({r["topics"] for r in retry}, {"query_agent", "user_message_broadcast"})
        query = next(r for r in retry if r["topics"] == "query_agent")
        self.assertEqual(query["context"]["search_attempt"], 2)
        self.assertIn("a | b", query["payload"]["messages"][0]["content"])
        final = research_context(research_phase="post_research", search_attempt=3,
                                 supported_findings=["A limited fact was supported."],
                                 evidence_gaps=["The central mechanism remains unsupported."])
        exhausted = self.recall_outputs([], final)
        self.assertEqual(len(exhausted), 1)
        self.assertEqual((exhausted[0]["topics"], exhausted[0]["process_status"]),
                         ("user_message_broadcast", "completed"))
        text = exhausted[0]["payload"]["choices"][0]["message"]["content"]
        self.assertIn("searched 3 times", text)
        self.assertIn("limited fact", text)
        self.assertIn("central mechanism", text)

    def test_post_search_evidence_returns_to_synthesis(self):
        results = self.recall_outputs(recall_items("New evidence"), research_context(
            research_phase="post_research", search_attempt=1, attempt_stats={"documents_ingested": 4}))
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["topics"], "synthesis_agent")
        self.assertIn("documents_ingested", results[0]["payload"]["messages"][0]["content"])
        self.assertEqual(results[0]["context"]["synthesis_attempt"], 0)

    def test_direct_and_gateway_synthesis_entries_initialize_retry_state(self):
        for workflow in ["direct_source", "gateway_research"]:
            results = self.recall_outputs(recall_items("Source evidence"), research_context(
                workflow_kind=workflow, research_phase="evidence_review"))
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["topics"], "synthesis_agent")
            self.assertEqual(results[0]["context"]["synthesis_attempt"], 0)
            self.assertNotIn("synthesis_request", results[0]["context"])

    def test_synthesis_answer_is_only_terminal_user_response(self):
        context = research_context(research_phase="evidence_review", search_attempt=1)
        results = self.synthesis_outputs(synthesis_result(answer="Grounded answer."), context)
        self.assertEqual(len(results), 1)
        answer = results[0]
        self.assertEqual((answer["topics"], answer["process_status"]),
                         ("user_message_broadcast", "completed"))
        self.assertEqual(answer["payload"]["choices"][0]["message"]["content"], "Grounded answer.")
        primary = route_for("Research Analyst", ".ChatCompletionResponse", "$Exhausted")
        state = {}
        update_state(primary, answer, state)
        self.assertEqual(list(state["terminal_request_ids"]), ["request-7"])
        self.assertEqual(state["conversation_history"]["user_socket:alice"]["request-7"]["assistant"], "Grounded answer.")
        self.assertEqual(self.synthesis_outputs(synthesis_result(), context, state), [])

    def test_gateway_research_results_return_to_the_gateway(self):
        # A request from another guild comes in through the Research Gateway;
        # its answer goes back as ResearchResults on the gateway's topic.
        gateway = next(a for a in BLUEPRINT["spec"]["agents"] if a["name"] == "Research Gateway")
        self.assertIn("outbound", gateway["additional_topics"])
        self.assertEqual(gateway["properties"]["input_formats"], [RESEARCH_REQUEST])
        # Its agents' activity on the request goes back the same way (service-activity.md).
        self.assertEqual(gateway["properties"]["output_formats"],
                         [RESEARCH_RESULTS, "rustic_ai.core.guild.agent_ext.mixins.health.AgentActivity"])
        context = research_context(workflow_kind="gateway_research", correlation_id="external-1",
                                   request_id="external-1", research_phase="evidence_review",
                                   max_search_attempts=1)

        def returned(results):
            back = [r for r in results if r["topics"] == "outbound"]
            self.assertLessEqual(len(back), 1)
            for result in back:
                self.assertEqual(result["format"], RESEARCH_RESULTS)
            return back[0]["payload"] if back else None

        self.assertEqual(returned(self.synthesis_outputs(synthesis_result(answer="Grounded answer."), context)),
                         {"correlation_id": "external-1", "answer": "Grounded answer.", "success": True})
        # Insufficient evidence before any search starts the search, and sends nothing back yet.
        before_search = self.synthesis_outputs(synthesis_result(
            status="insufficient_evidence", answer="", gaps=["No source covers it."]), context)
        self.assertIsNone(returned(before_search))
        self.assertEqual([r["topics"] for r in before_search], ["query_agent"])
        self.assertEqual(before_search[0]["context"]["search_attempt"], 1)
        self.assertIn("Search attempt: 1 of 1", before_search[0]["payload"]["messages"][0]["content"])
        searched = {**context, "search_attempt": 1}
        insufficient = returned(self.synthesis_outputs(synthesis_result(
            status="insufficient_evidence", answer="", gaps=["No source covers it."]), searched))
        self.assertEqual((insufficient["correlation_id"], insufficient["success"]), ("external-1", False))
        draft = returned(self.synthesis_outputs(synthesis_result(
            status="insufficient_evidence", answer="Most of it holds [1].", gaps=["No source covers the rest."]),
            searched))
        self.assertTrue(draft["success"])
        self.assertIn("Most of it holds [1].", draft["answer"])
        self.assertIn("No source covers the rest.", draft["answer"])
        # An invalid answer gets one correction first; only its result goes back.
        first = self.synthesis_outputs("not json", context)
        self.assertIsNone(returned(first))
        self.assertEqual([r["topics"] for r in first], ["synthesis_agent"])
        retried = returned(self.synthesis_outputs("still not json", {**context, "synthesis_attempt": 1}))
        self.assertEqual((retried["correlation_id"], retried["success"]), ("external-1", False))
        failed = [out for out in outputs("Research Analyst", ".ChatCompletionError", {"message": "PRIVATE"}, context)
                  if out["topics"] == "outbound"]
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["payload"]["success"], False)
        self.assertNotIn("PRIVATE", json.dumps(failed[0]["payload"]))
        # An interactive request is answered in the chat only.
        interactive = research_context(research_phase="evidence_review")
        self.assertIsNone(returned(self.synthesis_outputs(synthesis_result(), interactive)))
        self.assertEqual([out for out in outputs("Research Analyst", ".ChatCompletionError", {"message": "x"},
                                                 interactive) if out["topics"] == "outbound"], [])

    def test_synthesis_insufficiency_retries_with_findings_and_gaps(self):
        result = synthesis_result(status="insufficient_evidence", answer="",
                                  findings=["One supported point."],
                                  gaps=["Direct clinical evidence is missing."])
        context = research_context(research_phase="evidence_review", search_attempt=1,
                                   previous_queries=["first", "second"])
        routed = self.synthesis_outputs(result, context)
        self.assertEqual({r["topics"] for r in routed}, {"query_agent", "user_message_broadcast"})
        query = next(r for r in routed if r["topics"] == "query_agent")
        progress = next(r for r in routed if r["topics"] == "user_message_broadcast")
        self.assertEqual(query["context"]["search_attempt"], 2)
        self.assertEqual(query["context"]["supported_findings"], ["One supported point."])
        self.assertEqual(query["context"]["evidence_gaps"], ["Direct clinical evidence is missing."])
        self.assertIn("first | second", query["payload"]["messages"][0]["content"])
        self.assertEqual(progress["process_status"], "running")
        self.assertIn("attempt 2 of 3", progress["payload"]["choices"][0]["message"]["content"])

    def test_synthesis_insufficiency_at_limit_is_transparent(self):
        result = synthesis_result(status="insufficient_evidence", answer="",
                                  findings=["A related effect is documented."],
                                  gaps=["The claimed causal connection is not documented."])
        terminal = self.synthesis_outputs(result, research_context(
            research_phase="evidence_review", search_attempt=3))
        self.assertEqual(len(terminal), 1)
        self.assertEqual(terminal[0]["process_status"], "completed")
        text = terminal[0]["payload"]["choices"][0]["message"]["content"]
        self.assertIn("searched 3 times", text)
        self.assertIn("related effect", text)
        self.assertIn("causal connection", text)

    def test_invalid_synthesis_output_gets_one_bounded_corrective_retry(self):
        request = self.recall_outputs(recall_items("Grounded evidence"))[0]
        invalid = ["not json",
                   {"status": "answered", "answer": "Ungrounded", "supported_findings": ["bad"], "evidence_gaps": []},
                   {"status": "insufficient_evidence", "answer": "No gaps named", "supported_findings": [], "evidence_gaps": []},
                   '{"status":"answered","answer":$error("executed"),"supported_findings":[],"evidence_gaps":[]}',
                   '{"status":"insufficient_evidence","answer":$error("executed"),"supported_findings":[],"evidence_gaps":["gap"]}']
        for value in invalid:
            results = self.synthesis_outputs(value, request["context"],
                                             origin={"payload": request["payload"]})
            self.assertEqual(len(results), 1)
            self.assertEqual((results[0]["topics"], results[0]["process_status"]),
                             ("synthesis_agent", "running"))
            self.assertEqual(results[0]["context"]["synthesis_attempt"], 1)
            self.assertEqual(results[0]["context"]["synthesis_request"], request["payload"])
            self.assertEqual(results[0]["payload"]["max_tokens"], request["payload"]["max_tokens"])
            self.assertEqual(results[0]["payload"]["response_format"],
                             request["payload"]["response_format"])
            self.assertEqual(results[0]["payload"]["messages"][:-2], request["payload"]["messages"])
            self.assertEqual(results[0]["payload"]["messages"][-2]["role"], "assistant")
            correction = results[0]["payload"]["messages"][-1]
            self.assertEqual(correction["role"], "user")
            self.assertIn("Correction attempt 1 of 1", correction["content"])
            for field in ["status", "answer", "supported_findings", "evidence_gaps"]:
                self.assertIn(field, correction["content"])

        oversized = self.synthesis_outputs("x" * 5000, request["context"],
                                           origin={"payload": request["payload"]})[0]
        self.assertEqual(len(oversized["payload"]["messages"][-2]["content"]), 4000)
        unfinished = self.synthesis_outputs(synthesis_result(), request["context"], finish="length",
                                            origin={"payload": request["payload"]})[0]
        self.assertEqual((unfinished["topics"], unfinished["process_status"]),
                         ("synthesis_agent", "running"))

    def test_synthesis_retry_recovers_answer_or_insufficient_evidence_and_cleans_context(self):
        request = self.recall_outputs(recall_items("Grounded evidence"), research_context(
            search_attempt=1, previous_queries=["first", "second"]))[0]
        retry = self.synthesis_outputs("not json", request["context"],
                                       origin={"payload": request["payload"]})[0]
        answer = self.synthesis_outputs(synthesis_result(answer="Corrected answer."), retry["context"],
                                        origin={"payload": retry["payload"]})
        self.assertEqual(len(answer), 1)
        self.assertEqual((answer[0]["topics"], answer[0]["process_status"]),
                         ("user_message_broadcast", "completed"))
        self.assertEqual(answer[0]["payload"]["choices"][0]["message"]["content"],
                         "Corrected answer.")
        self.assertNotIn("synthesis_attempt", answer[0]["context"])
        self.assertNotIn("synthesis_request", answer[0]["context"])

        retry = self.synthesis_outputs("not json", request["context"],
                                       origin={"payload": request["payload"]})[0]
        corrected = synthesis_result(status="insufficient_evidence", answer="",
                                     findings=["One supported point."], gaps=["A gap remains."])
        routed = self.synthesis_outputs(corrected, retry["context"],
                                        origin={"payload": retry["payload"]})
        self.assertEqual({result["topics"] for result in routed},
                         {"query_agent", "user_message_broadcast"})
        for result in routed:
            self.assertNotIn("synthesis_attempt", result["context"])
            self.assertNotIn("synthesis_request", result["context"])

    def test_synthesis_retry_exhaustion_is_sanitized_terminal_and_suppresses_late_results(self):
        request = self.recall_outputs(recall_items("Grounded evidence"))[0]
        retry = self.synthesis_outputs("not json", request["context"],
                                       origin={"payload": request["payload"]})[0]
        exhausted = self.synthesis_outputs("still invalid PRIVATE", retry["context"],
                                           origin={"payload": retry["payload"]})
        self.assertEqual(len(exhausted), 1)
        terminal = exhausted[0]
        self.assertEqual((terminal["topics"], terminal["process_status"]),
                         ("user_message_broadcast", "error"))
        text = terminal["payload"]["choices"][0]["message"]["content"]
        self.assertIn("retrying", text)
        self.assertIn("rephrase", text)
        self.assertNotIn("PRIVATE", json.dumps(terminal))
        self.assertNotIn("synthesis_attempt", terminal["context"])
        self.assertNotIn("synthesis_request", terminal["context"])

        primary = route_for("Research Analyst", ".ChatCompletionResponse", "$Exhausted")
        state = {}
        update_state(primary, terminal, state)
        late = self.synthesis_outputs(synthesis_result(answer="Late answer."), retry["context"], state,
                                      origin={"payload": retry["payload"]})
        self.assertEqual(late, [])
        late_invalid = self.synthesis_outputs("late invalid", retry["context"], state,
                                              origin={"payload": retry["payload"]})
        self.assertEqual(late_invalid, [])

    def test_model_memory_and_splitter_failures_are_sanitized(self):
        cases = [("Question Interpreter", ".ChatCompletionError", {"message": "PRIVATE"}),
                 ("Search Planner", ".ChatCompletionError", {"message": "PRIVATE"}),
                 ("Research Analyst", ".ChatCompletionError", {"message": "PRIVATE"}),
                 ("Knowledge Base", ".MemoryAgentError", {"message": "PRIVATE"}),
                 ("Search Dispatcher", ".ErrorMessage", {"error_message": "PRIVATE"})]
        for agent, suffix, payload in cases:
            contains = {"Knowledge Base": "Research memory could not be accessed",
                        "Research Analyst": "interactive_research"}.get(agent)
            result = evaluate(route_for(agent, suffix, contains), payload, research_context())
            self.assertEqual((result["topics"], result["process_status"]),
                             ("user_message_broadcast", "error"))
            self.assertNotIn("PRIVATE", json.dumps(result["payload"]))

        retry_context = research_context(synthesis_attempt=1, synthesis_request={"messages": []})
        provider = evaluate(route_for("Research Analyst", ".ChatCompletionError", "interactive_research"),
                            {"message": "PRIVATE"}, retry_context)
        self.assertNotIn("synthesis_attempt", provider["context"])
        self.assertNotIn("synthesis_request", provider["context"])
        terminal_state = {"terminal_request_ids": [retry_context["request_id"]]}
        late = evaluate(route_for("Research Analyst", ".ChatCompletionError", "interactive_research"),
                        {"message": "PRIVATE"}, retry_context, terminal_state)
        self.assertIsNone(late)

    def test_attempt_events_are_namespaced_and_barrier_carries_stats(self):
        context = research_context(research_phase="search", search_attempt=2,
                                   research_run_id="request-7:research:2", expected_batches=2)
        scrape = evaluate(route_for("Web Reader", ".WebScrapingCompleted"),
                          {"id": "request-7:research:2:batch:0", "links": [{"url": "x"}]}, context)
        self.assertTrue(scrape["payload"]["event_id"].startswith("request-7:research:2:"))
        ingest = evaluate(route_for("Knowledge Base", ".IngestOutcome", '"event_type":"ingest_completed"'),
                          {"success": True, "error_message": None},
                          {**context, "scrape_batch_id": "batch-a", "document_id": "same-document"})
        self.assertIn(":batch-a:same-document", ingest["payload"]["event_id"])
        events = [scrape["payload"], {**scrape["payload"],
                  "event_id": "request-7:research:2:search-error:batch-1", "batch_id": "batch-1",
                  "document_count": 0, "search_failed": True}, ingest["payload"]]
        barrier = evaluate(route_for("Research Coordinator", ".AggregatedMessages"),
                           {"messages": {"data": events}, "correlation_id": "request-7:research:2"}, {})
        self.assertEqual(barrier["context"]["research_phase"], "post_research")
        self.assertEqual(barrier["context"]["attempt_stats"],
                         {"failed_searches": 1, "scrape_failures": 0, "documents_found": 1,
                          "documents_ingested": 1, "ingest_failures": 0})

    def test_unhandled_search_exception_is_a_unique_barrier_outcome(self):
        route = route_for("Web Search", ".ErrorMessage")
        context = research_context(research_phase="search", search_attempt=1,
                                   research_run_id="request-7:research:1", expected_batches=2,
                                   search_batch_id="request-7:research:1:batch:1")
        result = evaluate(route, {"error_type": "UNHANDLED_EXCEPTION",
                                  "error_message": "private provider failure"}, context)
        self.assertEqual(result["topics"], "research_completion")
        self.assertEqual(result["payload"]["event_id"],
                         "request-7:research:1:search-error:request-7:research:1:batch:1")
        self.assertEqual(result["payload"]["batch_id"], "request-7:research:1:batch:1")
        self.assertTrue(result["payload"]["search_failed"])
        self.assertNotIn("private provider failure", json.dumps(result))

    def test_fatal_scraper_exception_completes_its_batch_without_leaking_details(self):
        route = route_for("Web Reader", ".ErrorMessage")
        context = research_context(research_phase="search", search_attempt=2,
                                   research_run_id="request-7:research:2", expected_batches=2,
                                   search_batch_id="request-7:research:2:batch:0")
        fatal = evaluate(route, {"agent_type": "scraper", "error_type": "UNHANDLED_EXCEPTION",
                                 "error_message": "private browser failure"}, context)
        duplicate = evaluate(route, {"agent_type": "scraper", "error_type": "UNHANDLED_EXCEPTION",
                                     "error_message": "private browser failure"}, context)
        self.assertEqual(fatal["topics"], "research_completion")
        self.assertEqual(fatal["payload"]["event_id"],
                         "request-7:research:2:scrape-fatal:request-7:research:2:batch:0")
        self.assertEqual(fatal["payload"]["batch_id"], "request-7:research:2:batch:0")
        self.assertTrue(fatal["payload"]["scrape_failed"])
        self.assertEqual(fatal["payload"]["document_count"], 0)
        self.assertEqual(duplicate["payload"]["event_id"], fatal["payload"]["event_id"])
        self.assertNotIn("private browser failure", json.dumps(fatal))

        ordinary = evaluate(route, {"agent_type": "scraper", "error_type": "HTTP_ERROR_403",
                                    "error_message": "private page failure"}, context)
        self.assertIsNone(ordinary)

        completed = evaluate(route_for("Web Reader", ".WebScrapingCompleted"),
                             {"id": "request-7:research:2:batch:1", "links": []}, context)
        events_by_id = {event["event_id"]: event for event in
                        [completed["payload"], duplicate["payload"], fatal["payload"]]}
        barrier = evaluate(route_for("Research Coordinator", ".AggregatedMessages"),
                           {"messages": {"data": list(events_by_id.values())},
                            "correlation_id": "request-7:research:2"}, {})
        self.assertEqual(barrier["context"]["attempt_stats"],
                         {"failed_searches": 0, "scrape_failures": 1, "documents_found": 0,
                          "documents_ingested": 0, "ingest_failures": 0})

    def test_fatal_direct_source_scrape_is_a_visible_terminal_error(self):
        route = route_for("Web Reader", ".ErrorMessage")
        context = research_context(workflow_kind="direct_source", research_run_id="request-7",
                                   expected_batches=1)
        result = evaluate(route, {"agent_type": "scraper", "error_type": "UNHANDLED_EXCEPTION",
                                  "error_message": "private filesystem failure"}, context)
        self.assertEqual((result["topics"], result["process_status"]),
                         ("user_message_broadcast", "error"))
        self.assertIn("could not be retrieved", result["payload"]["choices"][0]["message"]["content"])
        self.assertNotIn("private filesystem failure", json.dumps(result))

    def test_barrier_completion_accepts_partial_failure(self):
        expression = next(a["properties"]["aggregator"]["expression"] for a in BLUEPRINT["spec"]["agents"]
                          if a["id"] == "research_completion_barrier")
        messages = {"data": [{"expected_batches": 2, "event_type": "scrape_completed",
                              "event_id": "s0", "document_count": 1},
                             {"expected_batches": 2, "event_type": "scrape_completed",
                              "event_id": "s1", "document_count": 0},
                             {"event_type": "ingest_completed", "event_id": "i0", "success": False}]}
        self.assertTrue(Jsonata(expression).evaluate({"messages": messages}))

    def test_direct_source_does_not_enter_retry_loop(self):
        direct = research_context(workflow_kind="direct_source", research_phase="post_research")
        routed = self.recall_outputs([], direct)
        self.assertEqual(len(routed), 1)
        self.assertEqual(routed[0]["topics"], "user_message_broadcast")

    def test_complete_two_attempt_research_flow(self):
        context_request = intake("Why does fentanyl cause a bent posture?")
        recall_request = context_result(
            resolved(
                "What mechanisms could explain the bent posture observed after fentanyl use?",
                "The user asked about a posture associated with fentanyl use.",
            ),
            context_request["context"],
        )
        first_start = self.recall_outputs([], recall_request["context"])
        first_query_request = next(r for r in first_start if r["topics"] == "query_agent")
        query_route = route_for("Search Planner", ".ChatCompletionResponse")
        first_queries = evaluate(
            query_route,
            chat_payload({
                "strategy": "Search clinical descriptions and mechanisms.",
                "queries": ["fentanyl bent posture clinical reports", "fentanyl muscle rigidity posture mechanism"],
            }),
            first_query_request["context"],
        )
        self.assertEqual(first_queries["context"]["research_run_id"], "123456:research:1")

        scrape_route = route_for("Web Reader", ".WebScrapingCompleted")
        first_events = [
            evaluate(scrape_route, {"id": query["search_query"]["id"], "links": []},
                     {**first_queries["context"], "search_batch_id": query["batch_id"]})["payload"]
            for query in first_queries["payload"]["queries"]
        ]
        first_barrier = evaluate(
            route_for("Research Coordinator", ".AggregatedMessages"),
            {"messages": {"data": first_events}, "correlation_id": "123456:research:1"},
            {},
        )
        second_start = self.recall_outputs([], first_barrier["context"])
        second_query_request = next(r for r in second_start if r["topics"] == "query_agent")
        self.assertEqual(second_query_request["context"]["search_attempt"], 2)
        second_queries = evaluate(
            query_route,
            chat_payload({
                "strategy": "Use toxicology and emergency-medicine terminology.",
                "queries": ["opioid induced rigidity truncal flexion toxicology", "fentanyl wooden chest syndrome posture emergency medicine"],
            }),
            second_query_request["context"],
        )
        self.assertEqual(second_queries["context"]["research_run_id"], "123456:research:2")
        self.assertEqual(len(second_queries["context"]["previous_queries"]), 4)

        evidence = self.recall_outputs(
            recall_items("Clinical evidence with source provenance."),
            {**second_queries["context"], "research_phase": "post_research", "attempt_stats": {
                "failed_searches": 0, "scrape_failures": 0, "documents_found": 1,
                "documents_ingested": 1, "ingest_failures": 0}},
        )
        synthesis_request = next(r for r in evidence if r["topics"] == "synthesis_agent")
        final = self.synthesis_outputs(
            synthesis_result(answer="The available clinical evidence supports a limited mechanism-based answer."),
            synthesis_request["context"],
        )
        self.assertEqual(len(final), 1)
        self.assertEqual((final[0]["topics"], final[0]["process_status"]),
                         ("user_message_broadcast", "completed"))


class ConversationHistoryTest(unittest.TestCase):
    def record_answer(self, state, question, answer, message_id):
        request = intake(question, state, message_id=message_id)
        update_state(DECISION, request, state)
        context = {**request["context"], "research_phase": "evidence_review"}
        route = route_for("Research Analyst", ".ChatCompletionResponse", "$Exhausted")
        routed = evaluate(route, chat_payload(synthesis_result(answer=answer)), context, state)
        update_state(route, routed, state)

    def test_history_is_scoped_bounded_and_survives_restart(self):
        from rustic_ai.core.state.manager.diskcache_state_manager import DiskCacheStateManager
        from rustic_ai.core.state.models import StateFetchRequest, StateUpdateRequest
        state = {"conversation_history": {"user_socket:bob": [
            {"current_id": 8, "user": "PRIVATE", "assistant": "PRIVATE"}]}}
        for index in range(5):
            self.record_answer(state, str(index) * 2500, "A" * 2500, 1000 + index)
        history = state["conversation_history"]["user_socket:alice"]
        self.assertEqual(sorted(history), ["1002", "1003", "1004"])
        self.assertTrue(all(len(t["user"]) == 2000 and len(t["assistant"]) == 2000 for t in history.values()))
        self.assertEqual(state["conversation_history"]["user_socket:bob"][0]["user"], "PRIVATE")
        with TemporaryDirectory(prefix="research-history-") as directory:
            manager = DiskCacheStateManager(cache_dir=directory)
            manager.update_state(StateUpdateRequest(state_owner="guild", guild_id="qa-research",
                                 update_format="json-merge-patch", state_update=state))
            manager._cache.close()
            restarted = DiskCacheStateManager(cache_dir=directory)
            try:
                restored = restarted.get_state(StateFetchRequest(
                    state_owner="guild", guild_id="qa-research")).state
                followup = intake("What about that?", restored, message_id=2000)
                self.assertEqual(len(followup["payload"]["messages"]), 7)
                self.assertNotIn("PRIVATE", json.dumps(followup["payload"]))
            finally:
                restarted._cache.close()

    def test_terminal_request_ids_are_bounded(self):
        route = route_for("Research Analyst", ".ChatCompletionResponse", "$Exhausted")
        # A chat from an earlier version keeps a list; it is rewritten as an object, its ids older than any new one.
        state = {"terminal_request_ids": [f"old-{i}" for i in range(100)]}
        for message_id in [999, 1000]:
            request = intake("question", state, message_id=message_id)
            context = {**request["context"], "research_phase": "evidence_review"}
            routed = evaluate(route, chat_payload(synthesis_result()), context, state)
            update_state(route, routed, state)
        ids = state["terminal_request_ids"]
        self.assertEqual(len(ids), 100)
        self.assertNotIn("old-0", ids)
        self.assertNotIn("old-1", ids)
        self.assertIn("999", ids)
        self.assertIn("1000", ids)
        # A finished request's late answer is dropped, whichever shape the ids have.
        self.assertIsNone(evaluate(route, chat_payload(synthesis_result()), context, state))
        legacy = {"terminal_request_ids": [context["request_id"]]}
        self.assertIsNone(evaluate(route, chat_payload(synthesis_result()), context, legacy))


try:
    from rustic_ai.uniko_agent.models import IngestDocumentRequest, RecallRequest
except ImportError:  # pragma: no cover - runs only where rusticai-uniko-agent is installed
    IngestDocumentRequest = RecallRequest = None

EVIDENCE_SESSION = "corpus:uniko-research:evidence"


@unittest.skipIf(IngestDocumentRequest is None, "rusticai-uniko-agent is not installed")
class UnikoMemoryProtocolTest(unittest.TestCase):
    """Every Knowledge Base request the routes build is valid for rusticai-uniko-agent 0.1.0."""

    def assert_recall(self, routed):
        self.assertEqual(routed["topics"], "memory_recall")
        request = RecallRequest.model_validate(routed["payload"])
        self.assertEqual(request.scope.sessions, [EVIDENCE_SESSION])
        self.assertEqual([kind.value if hasattr(kind, "value") else kind for kind in request.allowed_record_kinds],
                         ["external_evidence"])

    def direct_upload_recall(self, success=True):
        """An upload's ingest outcome completes a one-document barrier run, whose route builds the recall.

        rustic-ai core never delivers a message back to its sender, so the Knowledge Base cannot send
        itself this recall."""
        [ingest] = split(intake("Who owns procurement?", attachments=[
            {"type": "file_url", "file_url": {"name": "policy.pdf", "url": "policy.pdf"}}]))
        events = outputs("Knowledge Base", ".IngestOutcome", {"success": success}, ingest["context"])
        self.assertEqual({event["topics"] for event in events}, {"research_completion"})
        self.assertEqual(sorted(event["payload"]["event_type"] for event in events),
                         ["ingest_completed", "scrape_completed"])
        barrier = [a for a in BLUEPRINT["spec"]["agents"] if a["id"] == "research_completion_barrier"][0]
        check = barrier["properties"]["aggregator"]["expression"]
        data = {"messages": {"data": [event["payload"] for event in events]}}
        self.assertTrue(Jsonata(check).evaluate(data))
        run = events[0]["context"]["research_run_id"]
        recall = evaluate(route_for("Research Coordinator", ".AggregatedMessages"),
                          {"messages": {"data": [event["payload"] for event in events]}, "correlation_id": run}, {})
        self.assertEqual(recall["payload"]["query"], "Who owns procurement?")
        self.assertEqual(recall["context"]["workflow_kind"], "direct_source")
        return recall

    def test_retries_go_through_the_relay_and_back_to_their_agent(self):
        request = intake("What is quantum entanglement?")
        retry = evaluate(route_for("Question Interpreter", ".ChatCompletionResponse"),
                         chat_payload("not json"), request["context"])
        self.assertEqual((retry["topics"], retry["context"]["retry_topic"]), ("research_retry", "question_context"))
        back = relayed(retry)
        self.assertEqual((back["topics"], back["format"]), ("question_context", retry["format"]))
        self.assertNotIn("retry_topic", back["context"])
        self.assertEqual(back["context"]["question_context_attempt"], 1)

    def test_failed_page_ingest_keeps_research_going(self):
        context = research_context(research_phase="search", research_run_id="request-7:research:1",
                                   scrape_batch_id="batch-a", document_id="page-1")
        routed = outputs("Knowledge Base", ".MemoryAgentError", {"error": "document_ingest_failed", "message": "x"},
                         context)
        self.assertEqual([r["topics"] for r in routed], ["research_completion"])
        event = routed[0]["payload"]
        self.assertEqual((event["event_type"], event["success"], event["document_id"]),
                         ("ingest_completed", False, "page-1"))

    def test_failed_upload_ingest_is_reported(self):
        routed = outputs("Knowledge Base", ".MemoryAgentError", {"error": "document_ingest_failed", "message": "x"},
                         research_context(workflow_kind="direct_source"))
        self.assertEqual([r["topics"] for r in routed], ["user_message_broadcast"])

    def test_memory_agent_core_errors_are_handled_like_memory_errors(self):
        # Validation failures, missing dependencies and unhandled exceptions
        # reach the guild as a core ErrorMessage, not a MemoryAgentError.
        page_context = research_context(research_phase="search", research_run_id="request-7:research:1",
                                        scrape_batch_id="batch-a", document_id="page-1")
        failure = {"agent_type": "MemoryAgent", "error_type": "UNHANDLED_EXCEPTION", "error_message": "secret"}
        routed = outputs("Knowledge Base", ".ErrorMessage", failure, page_context)
        self.assertEqual([r["topics"] for r in routed], ["research_completion"])
        self.assertEqual((routed[0]["payload"]["event_type"], routed[0]["payload"]["success"]),
                         ("ingest_completed", False))

        routed = outputs("Knowledge Base", ".ErrorMessage", failure, research_context())
        self.assertEqual([r["topics"] for r in routed], ["user_message_broadcast"])
        self.assertEqual(routed[0]["process_status"], "error")
        text = routed[0]["payload"]["choices"][0]["message"]["content"]
        self.assertNotIn("secret", text)

        unavailable = {**failure, "error_type": "DEPENDENCY_UNAVAILABLE"}
        routed = outputs("Knowledge Base", ".ErrorMessage", unavailable, research_context())
        self.assertIn("not set up correctly", routed[0]["payload"]["choices"][0]["message"]["content"])

    def test_recall_after_research_does_not_carry_one_pages_context(self):
        # A page can finish ingesting before the scraper reports its batch, so
        # the first event with a request context may be that page's.
        page_context = research_context(research_phase="search", research_run_id="request-7:research:1",
                                        scrape_batch_id="batch-a", document_id="page-1", expected_batches=1)
        ingest = evaluate(route_for("Knowledge Base", ".MemoryAgentError", "research_completion"),
                          {"error": "document_ingest_failed", "message": "x"}, page_context)
        barrier = evaluate(route_for("Research Coordinator", ".AggregatedMessages"),
                           {"messages": {"data": [ingest["payload"]]}, "correlation_id": "request-7:research:1"}, {})
        self.assertNotIn("document_id", barrier["context"])
        self.assertNotIn("scrape_batch_id", barrier["context"])
        routed = outputs("Knowledge Base", ".MemoryAgentError", {"error": "recall_failed", "message": "x"},
                         barrier["context"])
        self.assertEqual([r["topics"] for r in routed], ["user_message_broadcast"])

    def test_uploaded_file_names_become_valid_record_ids(self):
        for name, expected in [("Q3 report.pdf", "Q3-report.pdf"), ("résumé (final).pdf", "r-sum---final-.pdf"),
                               ("notes_v2.1:draft.txt", "notes_v2.1:draft.txt")]:
            [routed] = split(intake("Summarize this file", attachments=[
                {"type": "file_url", "file_url": {"name": name, "url": name}}]))
            request = IngestDocumentRequest.model_validate(routed["payload"])
            self.assertEqual(request.record_id, f"upload:123456:0:{expected}", name)
            self.assertEqual(request.source_id, f"file:{name}", name)
            self.assertEqual(request.media_link.name, name)

    def test_long_pages_and_papers_fit_the_source_limit(self):
        memory = [a for a in BLUEPRINT["spec"]["agents"] if a["id"] == "memory_agent"][0]
        self.assertEqual(memory["properties"]["max_source_bytes"], 16777216)
        self.assertEqual(memory["properties"]["recall_max_tokens"], 8000)

    def test_uploaded_file_is_ingested_from_the_guild_filesystem(self):
        [routed] = split(intake("Summarize this file", attachments=[
            {"type": "file_url", "file_url": {"name": "harbor-memo.txt", "url": "harbor-memo.txt"}}]))
        self.assertEqual(routed["topics"], "memory_ingest")
        request = IngestDocumentRequest.model_validate(routed["payload"])
        self.assertEqual((request.record_id, request.session_id),
                         ("upload:123456:0:harbor-memo.txt", EVIDENCE_SESSION))
        self.assertEqual((request.media_link.url, request.media_link.name), ("harbor-memo.txt", "harbor-memo.txt"))
        self.assertTrue(request.media_link.on_filesystem)

    def test_scraped_page_is_ingested_with_a_record_id(self):
        context = research_context(research_phase="search", research_run_id="request-7:research:1")
        page = {"id": "page-1", "url": "scrapes/page-1.md", "name": "page-1.md", "on_filesystem": True,
                "mimetype": "text/markdown", "metadata": {"request_id": "batch-a"}}
        routed = evaluate(route_for("Web Reader", ".MediaLink"), page, context)
        request = IngestDocumentRequest.model_validate(routed["payload"])
        self.assertEqual((request.record_id, request.session_id), ("web:page-1", EVIDENCE_SESSION))
        # Without the page's URL, its source falls back to the file it was saved as.
        self.assertEqual(request.source_id, "scrapes/page-1.md")
        self.assertEqual((routed["context"]["scrape_batch_id"], routed["context"]["document_id"]),
                         ("batch-a", "page-1"))

    def test_every_recall_request_selects_the_evidence_session(self):
        self.assert_recall(context_result(resolved(), research_context()))
        self.assert_recall(evaluate(route_for("Research Gateway", ".ResearchRequest", "gateway_research"),
                                    {"topic": "Research solar cells", "correlation_id": "external"}))
        self.assert_recall(self.direct_upload_recall())
        context = research_context(research_phase="search", research_run_id="request-7:research:1",
                                   expected_batches=1)
        scrape = evaluate(route_for("Web Reader", ".WebScrapingCompleted"),
                          {"id": "request-7:research:1:batch:0", "links": []}, context)
        barrier = evaluate(route_for("Research Coordinator", ".AggregatedMessages"),
                           {"messages": {"data": [scrape["payload"]]}, "correlation_id": "request-7:research:1"}, {})
        self.assert_recall(barrier)


def barrier_done(events):
    expression = next(a["properties"]["aggregator"]["expression"] for a in BLUEPRINT["spec"]["agents"]
                      if a["id"] == "research_completion_barrier")
    return bool(Jsonata(expression).evaluate({"messages": {"data": events}}))


def barrier(events, run):
    return evaluate(route_for("Research Coordinator", ".AggregatedMessages"),
                    {"messages": {"data": events}, "correlation_id": run}, {})


def scraped_page(request, page_id="page-1", url="https://example.com/article"):
    return {"id": page_id, "url": f"scraped_data/{page_id}.md", "name": f"{page_id}.md", "on_filesystem": True,
            "mimetype": "text/markdown", "metadata": {"request_id": request["payload"]["id"], "source_uri": url}}


def read_links(request, pages):
    """The Web Reader reads a link request's pages and the Knowledge Base ingests each: the barrier's events."""
    events = []
    for page in pages:
        ingest = evaluate(route_for("Web Reader", ".MediaLink"), page, request["context"])
        events += [out["payload"] for out in outputs("Knowledge Base", ".IngestOutcome", {"success": True},
                                                       ingest["context"])]
    done = evaluate(route_for("Web Reader", ".WebScrapingCompleted"),
                    {"id": request["payload"]["id"], "links": pages}, request["context"])
    return events + [done["payload"]]


class SourceTurnTest(unittest.TestCase):
    """Links and files shared in the chat are read as sources, then answered from what was read."""

    def test_a_link_alone_is_read_then_recalled_from_that_page_only(self):
        request = intake("https://example.com/article")
        self.assertEqual(request["topics"], "playwright_agent")
        self.assertEqual(request["payload"]["links"], [{"url": "https://example.com/article"}])
        page = scraped_page(request)
        ingest = evaluate(route_for("Web Reader", ".MediaLink"), page, request["context"])
        self.assertEqual(ingest["payload"]["source_id"], "https://example.com/article")
        events = read_links(request, [page])
        self.assertTrue(barrier_done(events))
        recall = barrier(events, request["context"]["research_run_id"])
        self.assertEqual(recall["topics"], "memory_recall")
        self.assertEqual(recall["payload"]["query"], "What does this source say?")
        self.assertEqual(recall["payload"]["scope"]["sources"], ["https://example.com/article"])
        self.assertEqual((recall["payload"]["item_limit"], recall["payload"]["max_characters"]), (20, 24000))
        if RecallRequest is not None:
            RecallRequest.model_validate(recall["payload"])
        answer = outputs("Knowledge Base", ".RecallResponse", {"items": recall_items("The page says so.")},
                         recall["context"])
        self.assertEqual([out["topics"] for out in answer], ["synthesis_agent"])

    def test_links_are_cleaned_of_punctuation_and_given_a_scheme(self):
        request = intake("Summarize www.example.com). and (see https://example.org/a_(b)).")
        self.assertEqual(request["payload"]["links"],
                         [{"url": "https://www.example.com"}, {"url": "https://example.org/a_(b)"}])
        self.assertEqual(request["context"]["workflow_kind"], "direct_source")

    def test_a_source_that_cannot_be_read_ends_with_a_message_once(self):
        request = intake("Summarize https://example.com/login")
        events = read_links(request, [])
        self.assertTrue(barrier_done(events))
        routed = barrier(events, request["context"]["research_run_id"])
        self.assertEqual((routed["topics"], routed["process_status"]), ("user_message_broadcast", "error"))
        self.assertIn("couldn't read that source", routed["payload"]["choices"][0]["message"]["content"])
        state = {}
        update_state(DECISION, request, state)
        update_state(route_for("Research Coordinator", ".AggregatedMessages"), routed, state)
        self.assertIn("123456", state["terminal_request_ids"])
        turn = state["conversation_history"]["user_socket:alice"]["123456"]
        self.assertIn("https://example.com/login", turn["user"])
        self.assertIn("couldn't read", turn["assistant"])

    def test_a_question_with_a_link_reads_the_link_then_researches_the_question(self):
        question = ("I have been reading about sleep and memory. " * 6
                    + "Does https://example.com/study hold up against other research on sleep and memory in adults?")
        request = intake(question)
        self.assertEqual(request["topics"], "playwright_agent")
        self.assertTrue(request["context"]["research_after_source"])
        events = read_links(request, [scraped_page(request, url="https://example.com/study")])
        interpret = barrier(events, request["context"]["research_run_id"])
        self.assertEqual((interpret["topics"], interpret["format"]),
                         ("question_context", "rustic_ai.core.guild.agent_ext.depends.llm.models.ChatCompletionRequest"))
        self.assertEqual(interpret["payload"]["messages"][-1]["content"], question)
        self.assertEqual(interpret["context"]["workflow_kind"], "interactive_research")
        self.assertNotIn("research_after_source", interpret["context"])
        recall = context_result(resolved("Does the study on sleep and memory hold up?"), interpret["context"])
        self.assertEqual(recall["topics"], "memory_recall")
        self.assertNotIn("sources", recall["payload"]["scope"])
        self.assertEqual(recall["context"]["workflow_kind"], "interactive_research")

    def test_a_short_request_around_a_link_is_a_source_turn(self):
        request = intake("Summarize this for me, please: https://example.com/article")
        self.assertNotIn("research_after_source", request["context"])
        self.assertEqual(request["context"]["memory_lookup"], "Summarize this for me, please:")

    def test_a_file_with_no_text_is_recalled_with_a_default_question(self):
        [ingest] = split(intake("", attachments=[{"type": "file_url", "file_url": {"name": "q3.pdf", "url": "q3.pdf"}}]))
        events = [out["payload"] for out in outputs("Knowledge Base", ".IngestOutcome", {"success": True},
                                                     ingest["context"])]
        recall = barrier(events, ingest["context"]["research_run_id"])
        self.assertEqual(recall["payload"]["query"], "What does this source say?")
        self.assertEqual(recall["payload"]["scope"]["sources"], ["file:q3.pdf"])

    def test_every_file_is_ingested_and_counted_once(self):
        files = [{"type": "file_url", "file_url": {"name": f"part-{i}.pdf", "url": f"part-{i}.pdf"}} for i in range(3)]
        request = intake("Compare these reports", attachments=files)
        self.assertEqual(request["context"]["expected_batches"], 3)
        ingests = split(request)
        self.assertEqual([i["topics"] for i in ingests], ["memory_ingest"] * 3)
        self.assertEqual(len({i["payload"]["record_id"] for i in ingests}), 3)
        events = []
        for index, ingest in enumerate(ingests):
            self.assertFalse(events and barrier_done(events))
            outcome = {"success": index != 1}
            events += [out["payload"] for out in outputs("Knowledge Base", ".IngestOutcome", outcome, ingest["context"])]
        self.assertEqual(len({e["event_id"] for e in events}), 6)
        self.assertTrue(barrier_done(events))
        recall = barrier(events, request["context"]["research_run_id"])
        self.assertEqual(recall["payload"]["scope"]["sources"], ["file:part-0.pdf", "file:part-2.pdf"])
        self.assertEqual(recall["context"]["attempt_stats"]["ingest_failures"], 1)

    def test_a_file_that_fails_to_ingest_still_completes_its_batch(self):
        files = [{"type": "file_url", "file_url": {"name": f"part-{i}.pdf", "url": f"part-{i}.pdf"}} for i in range(2)]
        first, second = split(intake("", attachments=files))
        events = [out["payload"] for out in outputs("Knowledge Base", ".IngestOutcome", {"success": True},
                                                     first["context"])]
        failed = outputs("Knowledge Base", ".MemoryAgentError", {"error": "document_ingest_failed", "message": "x"},
                         second["context"])
        self.assertEqual([out["topics"] for out in failed], ["research_completion"])
        events += [out["payload"] for out in failed]
        self.assertTrue(barrier_done(events))
        self.assertEqual(barrier(events, first["context"]["research_run_id"])["topics"], "memory_recall")

    def test_source_turns_are_in_the_conversation_history(self):
        state = {}
        request = intake("Summarize https://example.com/article", state)
        update_state(DECISION, request, state)
        followup = intake("What does it say about costs?", state, message_id=123457)
        self.assertIn("https://example.com/article", followup["payload"]["messages"][0]["content"])


class ResearchLimitsTest(unittest.TestCase):
    def test_every_recall_reads_twenty_items_and_24000_characters(self):
        recalls = [context_result(resolved(), intake("What is entanglement?")["context"]),
                   evaluate(route_for("Research Gateway", ".ResearchRequest", "gateway_research"),
                            {"topic": "Research solar cells", "correlation_id": "external"})]
        context = research_context(research_phase="search", search_attempt=1, research_run_id="request-7:research:1",
                                   expected_batches=1, attempt_queries=["query one", "query two"])
        scrape = evaluate(route_for("Web Reader", ".WebScrapingCompleted"),
                          {"id": "request-7:research:1:batch:0", "links": []}, context)
        recalls.append(barrier([scrape["payload"]], "request-7:research:1"))
        for recall in recalls:
            self.assertEqual((recall["payload"]["item_limit"], recall["payload"]["max_characters"]), (20, 24000))
        self.assertIn("query one | query two", recalls[-1]["payload"]["query"])
        self.assertNotIn("sources", recalls[-1]["payload"]["scope"])

    def test_social_sites_are_filtered_by_host(self):
        route = next(r for r in ROUTES if r.get("agent", {}).get("name") == "Web Search"
                     and r["message_format"].endswith(".SERPResults"))
        urls = ["https://www.Reddit.com/r/x", "https://x.com/post", "https://m.facebook.com/p",
                "https://example.com/twitter-study", "https://boxing.com/a", "https://www.tiktok.com/@a",
                "https://journal.org/paper"]
        out = Jsonata(route["transformer"]["expression"]).evaluate({"id": "q", "results": [{"url": u} for u in urls]})
        self.assertEqual([link["url"] for link in out["links"]],
                         ["https://example.com/twitter-study", "https://boxing.com/a", "https://journal.org/paper"])

    def test_search_failures_add_up_across_attempts(self):
        def attempt(context, failed):
            events = [{"event_type": "scrape_completed", "event_id": f"e{i}", "expected_batches": 2,
                       "document_count": 0, "search_failed": i < failed, "request_context": context}
                      for i in range(2)]
            return barrier(events, "run")["context"]
        first = attempt(research_context(search_attempt=1), 2)
        second = attempt({**first, "search_attempt": 2}, 1)
        self.assertEqual(second["research_totals"], {"searches": 4, "failed_searches": 3, "documents_ingested": 0})
        self.assertEqual(second["attempt_stats"]["failed_searches"], 1)


class DraftAnswerTest(unittest.TestCase):
    def synthesis(self, result, context, state=None):
        return [relayed(out) for out in outputs("Research Analyst", ".ChatCompletionResponse", chat_payload(result),
                                                context, state or {})]

    def test_a_draft_searches_again_and_is_shown_with_its_gaps_when_attempts_run_out(self):
        draft = synthesis_result("insufficient_evidence", "Most studies agree [1](https://a.org).",
                                 findings=["Most studies agree."], gaps=["No trial covers older adults."])
        routed = self.synthesis(draft, research_context(research_phase="evidence_review", search_attempt=1))
        query = next(r for r in routed if r["topics"] == "query_agent")
        self.assertEqual(query["context"]["draft_answer"], "Most studies agree [1](https://a.org).")
        self.assertIn("No trial covers older adults.", query["payload"]["messages"][0]["content"])
        later = synthesis_result("insufficient_evidence", "", gaps=["Still no trial on older adults."])
        final = self.synthesis(later, {**query["context"], "research_phase": "evidence_review", "search_attempt": 3})
        self.assertEqual(len(final), 1)
        text = final[0]["payload"]["choices"][0]["message"]["content"]
        self.assertTrue(text.startswith("Most studies agree [1](https://a.org)."))
        self.assertIn("**Not established:**\n- Still no trial on older adults.", text)
        self.assertNotIn("couldn't find enough", text)
        recall = outputs("Knowledge Base", ".RecallResponse", {"items": []},
                         {**query["context"], "research_phase": "post_research", "search_attempt": 3})
        self.assertEqual(len(recall), 1)
        self.assertTrue(recall[0]["payload"]["choices"][0]["message"]["content"].startswith("Most studies agree"))

    def test_without_a_draft_the_findings_are_listed(self):
        result = synthesis_result("insufficient_evidence", "", findings=["One fact."], gaps=["A gap."])
        [final] = self.synthesis(result, research_context(research_phase="evidence_review", search_attempt=3))
        text = final["payload"]["choices"][0]["message"]["content"]
        self.assertIn("searched 3 times", text)
        self.assertIn("One fact.", text)

    def test_a_search_that_failed_every_time_is_named(self):
        totals = {"searches": 6, "failed_searches": 6, "documents_ingested": 0}
        result = synthesis_result("insufficient_evidence", "", gaps=["A gap."])
        [final] = self.synthesis(result, research_context(research_phase="evidence_review", search_attempt=3,
                                                          research_totals=totals))
        recall = outputs("Knowledge Base", ".RecallResponse", {"items": []},
                         research_context(research_phase="post_research", search_attempt=3, research_totals=totals,
                                          evidence_gaps=["A gap."]))
        for routed in [final, recall[0]]:
            text = routed["payload"]["choices"][0]["message"]["content"]
            self.assertIn("The web search failed every time; check the search provider.", text)
            self.assertNotIn("refine the question", text)
        partly = {"searches": 6, "failed_searches": 5, "documents_ingested": 1}
        [final] = self.synthesis(result, research_context(research_phase="evidence_review", search_attempt=3,
                                                          research_totals=partly))
        self.assertNotIn("failed every time", final["payload"]["choices"][0]["message"]["content"])

    def test_a_source_turn_shows_its_draft(self):
        result = synthesis_result("insufficient_evidence", "The memo covers Q3.", gaps=["Q4 is not covered."])
        [final] = self.synthesis(result, research_context(workflow_kind="direct_source", research_phase="evidence_review"))
        text = final["payload"]["choices"][0]["message"]["content"]
        self.assertIn("The memo covers Q3.", text)
        self.assertIn("Q4 is not covered.", text)


class FailureMessageTest(unittest.TestCase):
    GATEWAY = {"workflow_kind": "gateway_research", "correlation_id": "external-1", "request_id": "external-1",
               "max_search_attempts": 1}

    def test_gateway_failures_answer_the_other_app(self):
        context = research_context(**self.GATEWAY)
        cases = [("Knowledge Base", ".RecallResponse", {"items": []}, {"research_phase": "post_research"}),
                 ("Search Planner", ".ChatCompletionError", {"message": "PRIVATE"}, {}),
                 ("Search Planner", ".ErrorMessage", {"error_type": "DEPENDENCY_UNAVAILABLE", "error_message": "PRIVATE"}, {}),
                 ("Search Dispatcher", ".ErrorMessage", {"error_message": "PRIVATE"}, {}),
                 ("Knowledge Base", ".MemoryAgentError", {"error": "recall_failed", "message": "PRIVATE"}, {}),
                 ("Knowledge Base", ".ErrorMessage", {"error_type": "UNHANDLED_EXCEPTION", "error_message": "PRIVATE"}, {}),
                 ("Research Analyst", ".ErrorMessage", {"error_type": "UNHANDLED_EXCEPTION", "error_message": "PRIVATE"}, {})]
        for agent, suffix, payload, extra in cases:
            with self.subTest(agent=agent, format=suffix):
                back = [out for out in outputs(agent, suffix, payload, {**context, **extra}) if out["topics"] == "outbound"]
                self.assertEqual(len(back), 1)
                self.assertEqual((back[0]["format"], back[0]["payload"]["correlation_id"], back[0]["payload"]["success"]),
                                 (RESEARCH_RESULTS, "external-1", False))
                self.assertNotIn("PRIVATE", json.dumps(back[0]["payload"]))

    def test_model_agents_errors_end_the_question_naming_the_agent(self):
        for agent in ["Question Interpreter", "Search Planner", "Research Analyst"]:
            with self.subTest(agent=agent):
                route = route_for(agent, ".ErrorMessage")
                missing = evaluate(route, {"error_type": "DEPENDENCY_UNAVAILABLE", "error_message": "PRIVATE"},
                                   research_context(question_context_attempt=0, question_context_request={}))
                self.assertEqual((missing["topics"], missing["process_status"]), ("user_message_broadcast", "error"))
                text = missing["payload"]["choices"][0]["message"]["content"]
                self.assertIn(agent, text)
                self.assertNotIn("PRIVATE", text)
                self.assertNotIn("question_context_request", missing["context"])
                state = {}
                update_state(route, missing, state)
                self.assertIn("request-7", state["terminal_request_ids"])
                self.assertIsNone(evaluate(route, {"error_type": "X"}, research_context(), state))

    def test_messages_name_the_launch_form_settings(self):
        texts = json.dumps([r.get("transformer", {}).get("handler") for r in ROUTES])
        for old in ["Query Model", "Synthesis Model", "Memory Model", "Context Model", "Uniko memory profile"]:
            self.assertNotIn(old, texts)


class ConcurrentTurnsTest(unittest.TestCase):
    def answer(self, request, text, state):
        route = route_for("Research Analyst", ".ChatCompletionResponse", "$Exhausted")
        routed = evaluate(route, chat_payload(synthesis_result(answer=text)),
                          {**request["context"], "research_phase": "evidence_review"}, state)
        return route, routed

    def test_two_turns_sent_together_both_stay_in_history(self):
        state = {}
        stale = copy.deepcopy(state)
        first, second = intake("First?", stale, message_id=1001), intake("Second?", stale, message_id=1002)
        for request in [first, second]:
            update_state(DECISION, request, state)
        stale = copy.deepcopy(state)
        for request, text in [(first, "One."), (second, "Two.")]:
            route, routed = self.answer(request, text, stale)
            update_state(route, routed, state)
        history = state["conversation_history"]["user_socket:alice"]
        self.assertEqual({k: v["assistant"] for k, v in history.items()}, {"1001": "One.", "1002": "Two."})
        self.assertEqual(set(state["terminal_request_ids"]), {"1001", "1002"})

    def test_an_old_list_shaped_history_is_read_and_rewritten(self):
        state = {"current_id": 4, "terminal_request_ids": ["90"],
                 "conversation_history": {"user_socket:alice": [
                     {"current_id": 3, "user": "Old question?", "assistant": "Old answer."}]}}
        request = intake("And then?", state, message_id=2001)
        self.assertEqual(request["payload"]["messages"][:2], [{"role": "user", "content": "Old question?"},
                                                             {"role": "assistant", "content": "Old answer."}])
        self.assertEqual(request["context"]["current_id"], 5)
        update_state(DECISION, request, state)
        route, routed = self.answer(request, "New answer.", state)
        update_state(route, routed, state)
        history = state["conversation_history"]["user_socket:alice"]
        self.assertEqual(sorted(t["assistant"] for t in history.values()), ["New answer.", "Old answer."])
        followup = intake("More?", state, message_id=2002)
        self.assertEqual([m["content"] for m in followup["payload"]["messages"]],
                         ["Old question?", "Old answer.", "And then?", "New answer.", "More?"])
        self.assertEqual(set(state["terminal_request_ids"]), {"90", "2001"})

    def test_follow_ups_follow_each_users_own_latest_question(self):
        context = research_context(research_phase="evidence_review")
        state = {"current_ids": {"user_socket:alice": 7, "user_socket:bob": 9}, "current_id": 9}
        requests = [out for out in outputs("Research Analyst", ".ChatCompletionResponse",
                                           chat_payload(synthesis_result()), context, state)
                    if out["topics"] == "follow_up_agent"]
        self.assertEqual(len(requests), 1)


class LaunchPresetsTest(unittest.TestCase):
    SCHEMA = RAW_BLUEPRINT["spec"]["configuration_schema"]

    def test_presets_set_only_the_two_prompt_sections(self):
        manifest = load_package_file("ai.rustic.uniko-research", "manifest.json")["blueprint"]
        self.assertEqual(manifest["launch_question"], "What would you like to do?")
        presets = manifest["launch_presets"]
        self.assertEqual([p["id"] for p in presets], ["research-topic", "review-literature", "find-sources", "map-debate"])
        self.assertEqual([p["id"] for p in presets if p.get("recommended")], ["research-topic"])
        for preset in presets:
            self.assertLessEqual(set(preset.get("values", {})), {"search_focus", "answer_focus"})
            for value in preset.get("values", {}).values():
                self.assertLessEqual(len(value), 2000)
                self.assertNotIn("{{", value)

    def test_an_empty_section_renders_todays_prompt(self):
        import chevron
        agents = {a["id"]: a for a in RAW_BLUEPRINT["spec"]["agents"]}
        for agent, field in [("synthesis_agent", "answer_focus"), ("query_agent", "search_focus")]:
            prompt = agents[agent]["properties"]["default_system_prompt"]
            section = "{{#%s}}\n\n{{%s}}{{/%s}}" % (field, field, field)
            self.assertTrue(prompt.endswith(section), agent)
            self.assertEqual(chevron.render(prompt, {field: ""}), prompt[: -len(section)])
            self.assertTrue(chevron.render(prompt, {field: "Focus."}).endswith("\n\nFocus."))
            self.assertEqual(RAW_BLUEPRINT["spec"]["configuration"][field], "")

    def test_the_form_groups_agents_by_role(self):
        layout = self.SCHEMA["x-rustic-layout"]
        self.assertEqual(layout["order"], ["research", "synthesis_agent", "query_agent", "question_context_agent",
                                           "follow_up_agent"])
        research = next(s for s in layout["sections"] if s["id"] == "research")
        self.assertEqual(research["fields"], ["max_research_attempts", "serp_agent_search", "memory_agent_uniko"])
        for field in research["fields"]:
            self.assertEqual(self.SCHEMA["properties"][field]["x-rustic-field"]["section"], "research")
        self.assertIn("CAPTCHA", self.SCHEMA["properties"]["serp_agent_search"]["description"])
        for field in ["synthesis_agent_llm", "query_agent_llm", "question_context_agent_llm", "follow_up_agent_llm"]:
            self.assertEqual(self.SCHEMA["properties"][field]["title"], "Model")

    def test_prompts_cite_sources_and_resolve_pasted_passages(self):
        agents = {a["id"]: a for a in RAW_BLUEPRINT["spec"]["agents"]}
        self.assertIn("Cite each claim with the source number", agents["synthesis_agent"]["properties"]["default_system_prompt"])
        self.assertIn("pasted material", agents["question_context_agent"]["properties"]["default_system_prompt"])


class FollowUpSuggestionsTest(unittest.TestCase):
    """The Follow-up Suggester proposes questions to ask next after an answer the user sees."""

    STATE = {"current_id": 7}

    def follow_up_requests(self, result, context=None, state=None, finish="stop"):
        routed = outputs("Research Analyst", ".ChatCompletionResponse", chat_payload(result, finish),
                         context or research_context(research_phase="evidence_review"),
                         self.STATE if state is None else state)
        return [out for out in routed if out["topics"] == "follow_up_agent"]

    def suggestions(self, value, context=None, state=None, finish="stop"):
        return evaluate(route_for("Follow-up Suggester", ".ChatCompletionResponse"), chat_payload(value, finish),
                        context or research_context(), self.STATE if state is None else state)

    def test_an_answer_asks_for_follow_ups_with_the_question_and_answer(self):
        context = research_context(research_phase="evidence_review", synthesis_attempt=1,
                                   synthesis_request={"messages": []})
        requests = self.follow_up_requests(synthesis_result(answer="Entanglement links particles."), context)
        self.assertEqual(len(requests), 1)
        request = requests[0]
        self.assertTrue(request["format"].endswith(".ChatCompletionRequest"))
        prompt = request["payload"]["messages"][0]["content"]
        self.assertIn("What is entanglement?", prompt)
        self.assertIn("Entanglement links particles.", prompt)
        schema = request["payload"]["response_format"]
        self.assertEqual(schema["required"], ["questions"])
        self.assertEqual(schema["properties"]["questions"]["maxItems"], 3)
        # Thinking models such as Gemma 4 reason before they answer: 512 tokens ran out
        # before any questions, live.
        self.assertGreaterEqual(request["payload"]["max_tokens"], 2048)
        self.assertEqual(request["context"]["current_id"], 7)
        self.assertNotIn("synthesis_request", request["context"])
        self.assertNotIn("synthesis_attempt", request["context"])

    def test_no_follow_ups_without_an_answer_the_user_sees(self):
        cases = {
            "insufficient evidence": (synthesis_result("insufficient_evidence", "", gaps=["Need a source."]), {}),
            "invalid reply": ("not json", {}),
            "cut off": (synthesis_result(), {"finish": "length"}),
            "newer question": (synthesis_result(), {"state": {"current_id": 8}}),
            "already answered": (synthesis_result(),
                                 {"state": {"current_id": 7, "terminal_request_ids": ["request-7"]}}),
            "another app asked": (synthesis_result(),
                                  {"context": research_context(workflow_kind="gateway_research")}),
        }
        for name, (result, options) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.follow_up_requests(result, **options), [])

    def test_suggestions_become_prompts_for_the_user(self):
        routed = self.suggestions({"questions": [" How is it measured? ", "Who discovered it?",
                                                 "Is it used in computing?", "A fourth one?"]})
        self.assertEqual(routed["topics"], "user_message_broadcast")
        self.assertEqual(routed["format"], "rustic_ai.core.ui_protocol.types.PromptsFormat")
        self.assertEqual(routed["payload"], {"prompts": ["How is it measured?", "Who discovered it?",
                                                         "Is it used in computing?"]})

    def test_suggestions_close_the_request(self):
        # They are the latest message, and Studio shows work in progress until one is
        # completed or failed.
        route = route_for("Follow-up Suggester", "ChatCompletionResponse")
        self.assertEqual(route["process_status"], "completed")

    def test_bad_empty_or_late_suggestions_show_nothing(self):
        cases = {
            "empty list": ({"questions": []}, {}),
            "blank questions": ({"questions": ["  "]}, {}),
            "not json": ("Here are some questions: ...", {}),
            "wrong field": ({"suggestions": ["Why?"]}, {}),
            "not strings": ('{"questions": [1, 2]}', {}),
            "cut off": ({"questions": ["Why?"]}, {"finish": "length"}),
            "newer question": ({"questions": ["Why?"]}, {"state": {"current_id": 8}}),
        }
        for name, (value, options) in cases.items():
            with self.subTest(name):
                self.assertIsNone(self.suggestions(value, **options))

    def test_follow_up_errors_reach_no_one(self):
        route = route_for("Follow-up Suggester", ".ChatCompletionError")
        self.assertIsNone(route.get("destination"))
        self.assertIsNone(evaluate(route, {"message": "PRIVATE"}, research_context(), self.STATE))

    def test_its_model_follows_the_research_analysts_until_changed(self):
        field = RAW_BLUEPRINT["spec"]["configuration_schema"]["properties"]["follow_up_agent_llm"]
        self.assertEqual(field["x-rustic-field"], {"default_from": "synthesis_agent_llm"})
        self.assertEqual(field["x-rustic-profile"]["target"],
                         {"kind": "agent_dependency", "agent_id": "follow_up_agent", "dependency_key": "llm"})
        agents = {agent["id"]: agent for agent in BLUEPRINT["spec"]["agents"]}
        self.assertIn("follow_up_agent", agents["follow_up_agent"]["additional_topics"])



class RequestSorter(unittest.TestCase):
    def test_every_user_message_goes_to_the_request_sorter(self):
        [proxy] = [r for r in ROUTES if r.get("agent_type", "").endswith("UserProxyAgent")
                   and r.get("method_name") == "unwrap_and_forward_message"]
        self.assertEqual(proxy["destination"]["topics"], "SCOPE")
        self.assertIsNone(proxy.get("transformer"))

    def test_a_reply_goes_to_the_user_and_starts_no_research(self):
        state = {}
        routed = evaluate(DECISION, decision("What can you do for me?", reply="I'm Scholar."), state=state,
                          origin={"id": PROXY_FORWARD_ID, "sender": PROXY, "format": CHAT_REQUEST})
        self.assertEqual(routed["topics"], "user_message_broadcast")
        self.assertEqual(routed["payload"]["choices"][0]["message"]["content"], "I'm Scholar.")
        self.assertEqual(routed["process_status"], "completed")
        self.assertNotIn("forward_header", routed)
        update_state(DECISION, routed, state)
        self.assertNotIn("conversation_history", state)

    def test_a_research_request_is_forwarded_on_the_users_behalf(self):
        routed = intake("What is quantum entanglement?")
        self.assertEqual(routed["topics"], "question_context")
        self.assertEqual(routed["forward_header"], {"origin_message_id": PROXY_FORWARD_ID, "on_behalf_of": PROXY})
        self.assertEqual(routed["context"]["conversation_user"], "user_socket:alice")
        self.assertEqual(routed["context"]["request_id"], "123456")


if __name__ == "__main__":
    unittest.main()
