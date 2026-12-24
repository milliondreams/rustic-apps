"""Tests for the LLM Council app's launch prompts and display routes, against its packed blueprint."""

import json
from pathlib import Path
import re
import unittest

from jsonata import Jsonata

from blueprints import CHAT_REQUEST, PROXY_FORWARD_ID, blueprint_path, route_decision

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
    def test_every_agent_prompt_is_a_visible_multiline_launch_field(self):
        for agent_id, field in PROMPT_FIELDS.items():
            prop = SCHEMA["properties"][field]
            self.assertIn(field, SCHEMA["required"])
            self.assertEqual(prop["type"], "string")
            self.assertEqual(prop["minLength"], 1)
            self.assertEqual(prop["title"], "Instructions")
            # Not advanced: the instructions define each member.
            self.assertEqual(prop["x-rustic-field"], {"multiline": True})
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
AGGREGATED = "rustic_ai.core.agents.eip.aggregating_agent.AggregatedMessages"


def step(predicate):
    matches = [route for route in STEPS if predicate(route)]
    assert len(matches) == 1, f"expected one route, got {len(matches)}"
    return matches[0]


def run(route, data, research_guild_id=""):
    """Evaluates a route as a launch renders it: with the chat's research service, none by default."""
    handler = route["transformer"]["handler"].replace("{{research_guild_id}}", research_guild_id)
    return Jsonata(handler).evaluate(data)


DECISION = step(
    lambda r: (r.get("agent") or {}).get("name") == "Request Sorter"
    and (r.get("reason") or "").startswith("Stage 1")
)
PROXY = {"id": "upa-rohit", "name": "rohit"}


def decision(text, request_id, route="discuss"):
    """The Request Sorter's decision on a question the user proxy forwarded."""
    return {
        "payload": route_decision([{"type": "text", "text": text}], route=route, request_id=request_id,
                                  asker="rohit", topic="COUNCIL_OPINION", confidence=0.9),
        "origin": {"id": PROXY_FORWARD_ID, "sender": PROXY},
    }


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
        proxy = step(lambda r: (r.get("agent_type") or "").endswith("UserProxyAgent"))
        self.assertEqual(proxy["destination"]["topics"], "SCOPE")
        first = run(DECISION, decision("ALPHA", 101), "svc-1")
        second = run(DECISION, decision("BETA", 202), "svc-1")
        self.assertEqual(first["topics"], "COUNCIL_OPINION")
        self.assertEqual(first["context"], {"council_query": "ALPHA", "council_correlation_id": "101"})
        self.assertEqual(second["context"]["council_correlation_id"], "202")
        self.assertEqual(first["forward_header"], {"origin_message_id": PROXY_FORWARD_ID, "on_behalf_of": PROXY})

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
            and "AGGREGATE_REVIEWS" in r["transformer"]["handler"]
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


class LlmCouncilCaveatTest(unittest.TestCase):
    """A question answered without the research it could have had reaches the Chair with the caveat."""

    def chair_prompt(self, service):
        opinion = run(DECISION, decision("Which is better?", 101), service)
        member = step(
            lambda r: (r.get("origin_filter") or {}).get("origin_topic") == "COUNCIL_OPINION"
            and "AGGREGATE_OPINIONS" in r["transformer"]["handler"]
        )
        answered = run(member, {"payload": {"choices": [{"message": {"content": "A"}}]}, "context": opinion["context"]})
        to_review = step(
            lambda r: (r.get("agent") or {}).get("name") == "Opinion Aggregator" and r.get("message_format") == AGGREGATED
        )
        review = run(to_review, {"payload": {"correlation_id": "101", "messages": [{"data": answered["payload"]}] * 3}})
        reviewed = step(
            lambda r: (r.get("origin_filter") or {}).get("origin_topic") == "COUNCIL_REVIEW"
            and "AGGREGATE_REVIEWS" in r["transformer"]["handler"]
        )
        one = run(reviewed, {"payload": {"choices": [{"message": {"content": "1."}}]}, "context": review["context"]})
        to_chair = step(
            lambda r: (r.get("agent") or {}).get("name") == "Review Aggregator" and r.get("message_format") == AGGREGATED
        )
        prompt = run(to_chair, {"payload": {"correlation_id": "101", "messages": [{"data": one["payload"]}] * 3}})
        return opinion, prompt["payload"]["messages"][0]["content"][0]["text"]

    def test_without_a_research_service_every_question_carries_the_caveat_to_the_chair(self):
        opinion, text = self.chair_prompt("")
        self.assertEqual(opinion["topics"], "COUNCIL_OPINION")
        self.assertTrue(opinion["context"]["council_caveat"])
        self.assertIn("The council answered without looking anything up.", text)
        self.assertIn('end it with this sentence: "This answer is not checked against current sources."', text)

    def test_without_a_research_service_the_router_is_not_asked(self):
        [sorter] = [a for a in SPEC["agents"] if a["name"] == "Request Sorter"]
        self.assertEqual(sorter["properties"]["default_route"], "research")
        rules = {r["name"]: [x["regex"] for x in r.get("rules") or []] for r in sorter["properties"]["routes"]}
        self.assertEqual(rules, {"research": [], "discuss": ["{{research_guild_id}}"]})
        for service, matches in (("", True), ("0b1c-svc", False)):
            regex = rules["discuss"][0].replace("{{research_guild_id}}", service)
            self.assertEqual(re.search(regex, "Who won last night's game?") is not None, matches)

    def test_with_a_research_service_a_question_to_research_waits_for_it(self):
        waiting = run(DECISION, decision("Who won last night's game?", 101, "research"), "svc-1")
        self.assertIsNone(waiting)
        now = run(DECISION, decision("Which is better?", 102), "svc-1")
        self.assertEqual(now["topics"], "COUNCIL_OPINION")

    def test_a_research_request_the_service_never_answers_goes_on_with_the_caveat(self):
        sent = run(
            step(lambda r: r.get("message_format") == "rustic_ai.router.models.RouteDecision"
                 and (r.get("reason") or "").startswith("Send a question to the chat's research service first")),
            decision("Who won last night's game?", 101, "research"), "svc-1")
        failed = step(lambda r: r.get("message_format") == "rustic_ai.core.guild.g2g.models.RemoteRequestFailed")
        self.assertEqual(failed["agent"]["name"], "Research Gateway")
        members = run(failed, {"payload": {"reason": "target_down", "target_guild": "svc-1"}, "context": sent["context"]})
        self.assertEqual(members["topics"], "COUNCIL_OPINION")
        self.assertTrue(members["context"]["council_caveat"])
        self.assertEqual(members["context"]["council_correlation_id"], "101")
        self.assertEqual(members["forward_header"]["origin_message_id"], PROXY_FORWARD_ID)

    def test_a_question_with_nothing_to_look_up_reaches_the_chair_without_it(self):
        opinion, text = self.chair_prompt("svc-1")
        self.assertNotIn("council_caveat", opinion["context"])
        self.assertNotIn("current sources", text)
        self.assertNotIn("without looking anything up", text)


class LlmCouncilSourcesTest(unittest.TestCase):
    """The research's links reach the Chair, and the numbers it cites become those links."""

    ONE, TWO = "[[1]](https://a.org/x_%28y%29)", "[[2]](https://b.org/z)"

    def turn(self, success=True):
        """The turn as each agent's route passes it on, from the research to the Chair's request."""
        found = step(lambda r: r.get("message_format") == "rustic_ai.showcase.uniko_research.ResearchResults")
        saved = {"council_query": "Q", "council_correlation_id": "101", "council_topic": "COUNCIL_OPINION",
                 "council_request": {"messages": [{"role": "user", "content": "Q"}]}}
        members = run(found, {"payload": {"success": success, "answer": f"It is so {self.ONE}, {self.TWO}."}, "context": saved})
        reply = {"choices": [{"message": {"content": "A [1]"}}]}

        def from_topic(topic, to):
            return step(lambda r: (r.get("origin_filter") or {}).get("origin_topic") == topic
                        and to in r["transformer"]["handler"])

        def aggregated(name):
            return step(lambda r: (r.get("agent") or {}).get("name") == name and r.get("message_format") == AGGREGATED)

        opinion = run(from_topic("COUNCIL_OPINION", "AGGREGATE_OPINIONS"), {"payload": reply, "context": members["context"]})
        review = run(aggregated("Opinion Aggregator"),
                     {"payload": {"correlation_id": "101", "messages": [{"data": opinion["payload"]}] * 3}})
        reviewed = run(from_topic("COUNCIL_REVIEW", "AGGREGATE_REVIEWS"), {"payload": reply, "context": review["context"]})
        return run(aggregated("Review Aggregator"),
                   {"payload": {"correlation_id": "101", "messages": [{"data": reviewed["payload"]}] * 3}})

    def final(self, text, context):
        route = display_route(lambda r: (r.get("agent") or {}).get("name") == "The Chair")
        shown = run(route, {"payload": {"choices": [{"message": {"content": text}}]}, "context": context})
        return shown["payload"]["choices"][0]["message"]["content"].removeprefix("## Final Response from the Chair\n\n")

    def test_the_chair_gets_the_research_with_its_links(self):
        text = self.turn()["payload"]["messages"][0]["content"][0]["text"]
        self.assertIn(self.ONE, text)
        self.assertTrue(text.endswith("by their numbers in this research, such as [1]."))

    def test_cited_numbers_become_links(self):
        context = self.turn()["context"]
        for wrote, shown in {
            "So [1].": f"So {self.ONE}.",
            "So [[2]].": f"So {self.TWO}.",
            "So [1, 2].": f"So {self.ONE}, {self.TWO}.",
            "So [1][2].": f"So {self.ONE}{self.TWO}.",
            "So [1], [2].": f"So {self.ONE}, {self.TWO}.",
            f"So {self.ONE}, [2].": f"So {self.ONE}, {self.TWO}.",
            "So [9].": "So [9].",
            "So [1, 9].": "So [1, 9].",
            "So [1](https://c.org).": "So [1](https://c.org).",
            "No source.": "No source.",
        }.items():
            self.assertEqual(self.final(wrote, context), shown)

    def test_without_research_nothing_changes(self):
        request = self.turn(success=False)
        self.assertNotIn("Cite the sources", request["payload"]["messages"][0]["content"][0]["text"])
        for context in (request.get("context"), {}, None):
            self.assertEqual(self.final("Options [1] and [2].", context), "Options [1] and [2].")


class LlmCouncilStepsTest(unittest.TestCase):
    """Members' answers and reviews reach the user as steps, and each review names
    the member behind each numbered response, from the senders the aggregator kept."""

    def test_answers_and_reviews_reach_the_user_as_steps(self):
        to_user = [
            route for route in STEPS
            if (route.get("destination") or {}).get("topics") == "user_message_broadcast"
        ]
        steps = {(r.get("origin_filter") or {}).get("origin_topic") for r in to_user if r.get("presentation") == "step"}
        self.assertEqual(steps, {"COUNCIL_OPINION", "COUNCIL_REVIEW"})
        chair = [r for r in to_user if (r.get("agent") or {}).get("name") == "The Chair"]
        self.assertEqual([r.get("presentation") for r in chair], [None])

    def test_a_review_opens_with_the_member_behind_each_response(self):
        route = step(
            lambda r: (r.get("origin_filter") or {}).get("origin_topic") == "COUNCIL_REVIEW"
            and r.get("presentation") == "step"
        )
        opinions = [
            {"type": CHAT_RESPONSE, "data": {}, "sender": {"id": f"council_member_{n}", "name": name}}
            for n, name in enumerate(("Analyst", "Devil's Advocate", "Explorer"), 1)
        ]
        result = run(
            route,
            {"payload": {"choices": [{"message": {"content": "1. Response_2"}}]}, "context": {"council_opinions": opinions}},
        )
        self.assertEqual(
            result["payload"]["choices"][0]["message"]["content"],
            "Response 1: Analyst · Response 2: Devil's Advocate · Response 3: Explorer\n\n1. Response_2",
        )


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "apps" / "llm-council"
MANIFEST = json.loads((ROOT / "build" / "packages" / "ai.rustic.llm-council" / "manifest.json").read_text())
PRESETS = MANIFEST["blueprint"]["launch_presets"]
TEXT_FIELDS = [f"council_member_{n}_name" for n in (1, 2, 3)] + list(PROMPT_FIELDS.values())


class LlmCouncilLaunchLayoutTest(unittest.TestCase):
    def test_each_member_and_the_chair_has_a_section_titled_by_role(self):
        sections = SCHEMA["x-rustic-layout"]["sections"]
        self.assertEqual(
            [(section["id"], section["title"]) for section in sections],
            [
                ("council_member_1", "First member"),
                ("council_member_2", "Second member"),
                ("council_member_3", "Third member"),
                ("chairman", "Chair"),
            ],
        )
        for section in sections:
            self.assertIn(section["id"], AGENTS)

    def test_fields_read_name_and_model(self):
        for n in (1, 2, 3):
            self.assertEqual(SCHEMA["properties"][f"council_member_{n}_name"]["title"], "Name")
            self.assertEqual(SCHEMA["properties"][f"council_member_{n}"]["title"], "Model")
        self.assertEqual(SCHEMA["properties"]["chairman_model"]["title"], "Model")


class LlmCouncilChairTest(unittest.TestCase):
    def test_the_chair_is_asked_to_answer_as_its_instructions_describe(self):
        route = step(
            lambda r: (r.get("agent") or {}).get("name") == "Review Aggregator"
            and r.get("message_format") == AGGREGATED
        )
        reviews = [{"data": {"choices": [{"message": {"content": "1. [Response_1] - clear"}}]}}]
        opinions = [answer("An answer", "101", "Q")]
        reviews[0]["data"].update({"council_query": "Q", "council_opinions": opinions})
        text = run(route, {"payload": {"correlation_id": "101", "messages": reviews}})["payload"]["messages"][0][
            "content"
        ][0]["text"]
        self.assertTrue(
            text.endswith(
                "As the Chair, synthesize all perspectives and give your final answer as your instructions describe."
            )
        )
        self.assertNotIn("most comprehensive", text)

    def test_the_chair_does_not_add_a_second_title(self):
        # Route 06 adds "## Final Response from the Chair".
        prompts = [SPEC["configuration"]["chairman_system_prompt"]]
        prompts += [preset["values"]["chairman_system_prompt"] for preset in PRESETS if preset.get("values")]
        for prompt in prompts:
            self.assertIn("Don't add a title; one is added for you.", prompt)


class LlmCouncilPresetsTest(unittest.TestCase):
    def test_the_question_and_the_presets(self):
        self.assertEqual(MANIFEST["blueprint"]["launch_question"], "What should the council help you do?")
        self.assertEqual(
            [preset["id"] for preset in PRESETS],
            ["balanced-view", "business-decision", "personal-decision", "review-draft", "stress-test-idea"],
        )
        self.assertEqual([preset["id"] for preset in PRESETS if preset.get("recommended")], ["balanced-view"])
        for preset in PRESETS:
            self.assertLessEqual(len(preset["title"]), 40)
            self.assertLessEqual(len(preset["summary"]), 80)
            self.assertNotIn("ask", preset)

    def test_the_recommended_preset_runs_today_s_council(self):
        self.assertFalse(PRESETS[0].get("values"))

    def test_every_other_preset_sets_all_seven_text_fields_and_no_model(self):
        for preset in PRESETS[1:]:
            values = preset["values"]
            self.assertEqual(sorted(values), sorted(TEXT_FIELDS), preset["id"])
            for field, value in values.items():
                prop = SCHEMA["properties"][field]
                self.assertGreaterEqual(len(value), prop["minLength"])
                self.assertLessEqual(len(value), prop["maxLength"])
                self.assertFalse(value.endswith("\n"), f"{preset['id']} {field}")

    def test_preset_prompts_come_from_the_app_s_files(self):
        for preset in PRESETS[1:]:
            folder = APP / "prompts" / "presets" / preset["id"]
            values = preset["values"]
            for n in (1, 2, 3):
                self.assertEqual(
                    values[f"council_member_{n}_system_prompt"], (folder / f"member-{n}.md").read_text()
                )
            self.assertEqual(values["chairman_system_prompt"], (folder / "chair.md").read_text())

    def test_a_preset_s_prompts_reach_their_agents(self):
        from rustic_ai.core.guild.builders import _render_json_template

        for preset in PRESETS[1:]:
            configuration = dict(SPEC["configuration"], **preset["values"])
            agents = {
                agent["id"]: agent
                for agent in json.loads(_render_json_template(json.dumps(SPEC["agents"]), configuration))
            }
            for agent_id, field in PROMPT_FIELDS.items():
                self.assertEqual(agents[agent_id]["properties"]["default_system_prompt"], preset["values"][field])
            self.assertEqual(agents["council_member_1"]["name"], preset["values"]["council_member_1_name"])
