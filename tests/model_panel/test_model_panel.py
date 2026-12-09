"""Offline checks for the model panel: no model server needed.

They catch drift between the panel and the apps (a renamed prompt or a changed
response format) and test the checks themselves on known good and bad replies.
"""

import json
import sys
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
