"""Offline checks for the model panel: no model server needed.

They catch drift between the panel and the apps (a renamed prompt or a changed
response format) and test the checks themselves on known good and bad replies.
"""

import json
import sys
from collections import Counter
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import cases  # noqa: E402
from panel import CaseError, Reply, Run, run_case, strict_json, validate  # noqa: E402


def reply(content="", tool_calls=None, finish="stop", reasoning=None):
    message = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    if reasoning:
        message["reasoning_content"] = reasoning
    return Reply({"choices": [{"message": message, "finish_reason": finish}]}, 0.1)


class Scripted:
    """A client that answers with the given replies, in order."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []

    def chat(self, run: Run, request: dict) -> Reply:
        self.requests.append(request)
        r = self.replies.pop(0)
        run.replies.append(r)
        return r


def test_every_prompt_and_schema_the_cases_read_exists():
    for name in ("question-context-agent.md", "query-agent.md", "synthesis-agent.md", "follow-up-agent.md"):
        assert cases.prompt(cases.SCHOLAR, name)
    schemas = cases.route_schemas(cases.SCHOLAR)
    for fields in (cases.QC_FIELDS, cases.QUERY_FIELDS, cases.SYNTH_FIELDS, cases.FOLLOW_FIELDS):
        assert fields in schemas, f"Scholar's routes no longer have a {fields} response format"
    assert cases.prompt(cases.ASSISTANT, "memory-assistant.md")
    assert "{{" not in cases.render(cases.prompt(cases.DEBATE, "actor-1-agent.md"),
                                    {"actor_1": "A", "actor_2": "B"} | cases.PROFILES)
    for n in (1, 2, 3):
        assert cases.prompt(cases.COUNCIL, f"council-member-{n}-system-prompt.md")
    assert cases.prompt(cases.COUNCIL, "chairman-system-prompt.md")
    assert cases._explorer_prompt().startswith("Answer the user's request clearly.")
    assert cases.prompt("starter-chat", "system.md")
    assert cases.prompt(cases.DATA, "react-data-analyst.md") and cases.prompt(cases.DATA, "codex-enrichment-llm.md")
    assert "API-post-search" in cases._clipper_tools()


def test_generated_tools_are_present():
    assert cases.TOOLS["web_scrape"]["function"]["name"] == "web_scrape"
    names = {t["function"]["name"] for t in cases.TOOLS["data_analyst"]}
    assert {"load_file", "query_dataset", "preview_dataset"} <= names


def test_case_ids_are_unique():
    ids = [(c.app, c.id) for c in cases.all_cases()]
    assert len(ids) == len(set(ids))


def test_validate_uses_refs_and_limits():
    schema = cases.TOOLS["web_scrape"]["function"]["parameters"]
    assert validate(schema, {"links": [{"url": "https://a.example"}]}) == []
    assert validate(schema, {}) == ["$.links missing"]
    assert validate({"type": "string", "maxLength": 3}, "abcd") == ["$ longer than 3"]


def test_strict_json_rejects_fences_raw_newlines_and_key_order():
    assert strict_json('{"a": 1, "b": 2}', ["a", "b"]) == {"a": 1, "b": 2}
    for bad in ('```json\n{"a": 1}\n```', '{"a": "line\nbreak"}', '{"b": 2, "a": 1}'):
        with pytest.raises(CaseError):
            strict_json(bad, ["a", "b"] if "b" in bad else None)


def test_reasoning_only_reply_fails():
    with pytest.raises(CaseError, match="reasoning only"):
        reply("", reasoning="thinking...").text()


def test_scholar_question_context_passes_after_one_correction():
    good = json.dumps({"status": "resolved", "resolved_query": "How does sleep affect memory?",
                       "context_summary": "", "clarification_question": ""})
    client = Scripted(reply("```json\n" + good + "\n```"), reply(good))
    case = next(c for c in cases.scholar_cases() if c.id == "qc_standalone")
    row = run_case(client, case)
    assert row["passed"] and row["retried"] and row["calls"] == 2
    assert client.requests[1]["messages"][-1]["content"] == cases.QC_RETRY


def test_scholar_synthesis_rejects_answered_with_gaps():
    bad = json.dumps({"status": "answered", "answer": "x", "supported_findings": [], "evidence_gaps": ["y"]})
    case = next(c for c in cases.scholar_cases() if c.id == "synth_answered_cites")
    row = run_case(Scripted(reply(bad), reply(bad)), case)
    assert not row["passed"] and "answered needs" in row["problem"]


def test_debate_check():
    cases._debate_check(cases.OPENING)
    with pytest.raises(CaseError, match="Belief"):
        cases._debate_check("A paragraph without the marker.")
    with pytest.raises(CaseError, match="paragraph"):
        cases._debate_check("One.\n\nTwo.\n**Belief:** Short claim here")


def test_council_ranking_parser():
    assert cases._ranking("1. [Response_1] - best\n2. [Response_3] - ok\n3. [Response_2] - wrong") == [1, 3, 2]
    assert cases._ranking("**1. Response_3** good\n2) Response_1\n3. Response 2") == [3, 1, 2]


def test_assistant_scrape_round_trip():
    call = {"id": "call_1", "type": "function",
            "function": {"name": "web_scrape", "arguments": json.dumps({"links": [
                {"url": "https://acme.example.com/pricing"}], "output_format": "text/markdown"})}}
    client = Scripted(reply("", [call], "tool_calls"),
                      reply("The Team plan costs $15 per user per month (https://acme.example.com/pricing)."))
    case = next(c for c in cases.assistant_cases() if c.id == "scrape_and_cite")
    row = run_case(client, case)
    assert row["passed"], row["problem"]
    assert client.requests[1]["messages"][-1]["role"] == "tool"


def test_debate_check_reads_the_belief_forms_route_01_accepts():
    body = "Machines only remix what they were given."
    for text in (f"{body}\n**Belief:** Creativity needs intent", f"{body}\nBelief: Creativity needs intent",
                 f"{body}\n**Belief: Creativity needs intent**", f"{body}\n**belief:** Creativity needs intent",
                 f"{body}\n- **Belief:** Creativity needs intent", f"{body} **Belief:** Creativity needs intent"):
        assert cases.belief(text)[1] == "Creativity needs intent", text
        cases._debate_check(text)
    for text in (body, f"My opponent holds a belief: that {body.lower()}", f"{body}\n**Belief:**"):
        assert cases.belief(text) is None, text
        with pytest.raises(CaseError, match="Belief"):
            cases._debate_check(text)


def test_debate_requests_carry_the_debate_as_6_1_0_sends_it():
    names = ("Futurist", "Philosopher")
    client = Scripted(*[reply(cases.OPENING) for _ in range(3)])
    for case in cases.debate_cases()[:3]:
        assert run_case(client, case)["passed"]
    opening, rebuttal, counter = (req["messages"] for req in client.requests)
    assert all(req["max_tokens"] == 2048 for req in client.requests)
    assert [m["role"] for m in opening] == ["system", "user"]
    assert opening[1] == {"role": "user", "content": cases.TOPIC, "name": "user"}
    # Debater 2's first turn: the topic and the opening merged, each headed by its speaker.
    assert [m["role"] for m in rebuttal] == ["system", "user"]
    assert rebuttal[1] == {"role": "user", "content": f"user: {cases.TOPIC}\n\nFuturist: {cases.OPENING}"}
    assert "Previous user reply" not in json.dumps(client.requests)
    # Debater 1's second turn: its opening as its own, the rebuttal named after the opponent.
    assert counter[1:] == [{"role": "user", "content": cases.TOPIC, "name": "user"},
                           {"role": "assistant", "content": cases.OPENING},
                           {"role": "user", "content": cases.REBUTTAL, "name": names[1]}]
    assert cases.safe_name("Marie Curie") == "Marie_Curie"


def test_agents_max_tokens_reach_the_requests():
    assert cases.agent_max_tokens(cases.COUNCIL, "council-member-1") == {"max_tokens": 2048}
    assert cases.agent_max_tokens(cases.COUNCIL, "chairman") == {"max_tokens": 3072}
    assert cases.agent_max_tokens(cases.EXPLORER, "model-agent-1") == {"max_tokens": 4096}
    assert cases.agent_max_tokens(cases.DEBATE, "actor-2-agent") == {"max_tokens": 2048}


def analyst_call(name, arguments, call_id="call_1"):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}


def test_data_desk_gets_one_retry_after_invalid_arguments():
    good = analyst_call("query_dataset", json.dumps({"query_string": "SELECT AVG(price) AS avg_price FROM p",
                                                     "input_datasets": {"p": "products"}}))
    bad = analyst_call("query_dataset", json.dumps({"query_language": "SQL", "query_string": "SELECT 1",
                                                    "input_datasets": {"p": "products"}}))
    case = next(c for c in cases.data_desk_cases() if c.id == "average_price")
    client = Scripted(reply("", [bad], "tool_calls"), reply("", [good], "tool_calls"),
                      reply("The average price is 42.57."))
    row = run_case(client, case)
    assert row["passed"] and row["retried"] and row["calls"] == 3, row["problem"]
    error = client.requests[1]["messages"][-1]
    assert error["role"] == "tool" and json.loads(error["content"])["error"]["code"] == "invalid_arguments"
    # A second invalid attempt ends the turn, as ReActAgent's tool_retry_exhausted does.
    row = run_case(Scripted(reply("", [bad], "tool_calls"), reply("", [bad], "tool_calls")), case)
    assert not row["passed"] and "after one retry" in row["problem"]


def test_a_case_over_120_seconds_fails():
    slow = reply("fine")
    slow.seconds = 121

    def run(client, r):
        client.chat(r, {}).text()

    row = run_case(Scripted(slow), cases.Case("X", "a", "slow", run))
    assert not row["passed"] and "over 120 s" in row["problem"]


def _scrape_call(call_id, links):
    return {"id": call_id, "type": "function",
            "function": {"name": "web_scrape", "arguments": json.dumps({"links": links,
                                                                       "output_format": "text/markdown"})}}


def test_assistant_gets_one_retry_after_a_rejected_scrape_call():
    empty = _scrape_call("call_1", [])
    good = _scrape_call("call_2", [{"url": "https://acme.example.com/pricing"}])
    case = next(c for c in cases.assistant_cases() if c.id == "scrape_and_cite")
    client = Scripted(reply("", [empty], "tool_calls"), reply("", [good], "tool_calls"),
                      reply("The Team plan costs $15 per user per month (https://acme.example.com/pricing)."))
    row = run_case(client, case)
    assert row["passed"] and row["retried"] and row["calls"] == 3, row["problem"]
    error = client.requests[1]["messages"][-1]
    assert error["role"] == "tool" and json.loads(error["content"])["error"]["code"] == "invalid_arguments"
    # A second invalid reply ends the turn, as the app's model_output_invalid does.
    row = run_case(Scripted(reply("", [empty], "tool_calls"), reply("", [empty], "tool_calls")), case)
    assert not row["passed"] and "second invalid" in row["problem"]


def test_a_valid_call_beside_a_rejected_one_is_not_run():
    calls = [_scrape_call("call_1", []), _scrape_call("call_2", [{"url": "https://acme.example.com/pricing"}])]
    with pytest.raises(cases._ScrapeRejected) as e:
        cases._check_scrape(reply("", calls, "tool_calls"))
    codes = [json.loads(result)["error"]["code"] for _, result in e.value.results]
    assert codes == ["invalid_arguments", "not_run"]


def test_routing_fixture_has_every_labelled_item_and_a_route_for_each():
    sets = {s["app"]: s for s in cases.ROUTING}
    for path in (Path(cases.__file__).parent / "routing").glob("*.json"):
        labelled = json.loads(path.read_text())
        fixture = sets[labelled["app"]]
        texts = {i["text"] for i in fixture["items"]}
        assert {c["text"] for c in labelled["cases"]} <= texts, f"regenerate fixtures/routing.json ({path.name})"
        for item in fixture["items"]:
            if "request" in item:
                enum = item["request"]["response_format"]["properties"]["route"]["enum"]
                assert item["expect"] in enum
    assert {c.app for c in cases.routing_cases()} == {"Scholar", "Council", "Agenda"}


def test_a_routing_reply_is_read_as_the_scope_agent_reads_it():
    routes = {"handle", "out_of_scope"}
    assert cases.routing_decision(reply('{"route": "out_of_scope", "confidence": 0.9}'), routes, "handle", 0.7) == (
        "out_of_scope"
    )
    assert cases.routing_decision(reply('{"route": "out_of_scope", "confidence": 0.5}'), routes, "handle", 0.7) == (
        "handle"
    )
    assert cases.routing_decision(reply("not json"), routes, "handle", 0.7) == "handle"
    assert cases.routing_decision(reply('{"route": "other", "confidence": 1}'), routes, "handle", 0.7) == "handle"


def test_councils_larger_routing_set_is_well_formed():
    labelled = json.loads((Path(cases.__file__).parent / "routing_eval" / "llm-council.json").read_text())["cases"]
    assert len(labelled) == 400
    assert Counter(c["expect"] for c in labelled) == {"research": 242, "discuss": 100, "either": 58}
    assert Counter(c["split"] for c in labelled) == {"dev": 106, "test": 294}
    assert len({(c["text"], json.dumps(c.get("history"))) for c in labelled}) == 400
    sorter = (cases.APPS / "llm-council" / "blueprint" / "agents" / "request-sorter.yaml").read_text()
    copied = [c["text"] for c in labelled if c["split"] == "test" and f"- {c['text']}\n" in sorter]
    assert not copied, "the router's examples must not contain test items"
