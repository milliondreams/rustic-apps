"""Route tests for the Debate Simulator app's packed blueprint (apps/debate-simulator)."""

import json
from pathlib import Path
import unittest

from jsonata import Jsonata

from blueprints import blueprint_path

BLUEPRINT = json.loads(
    blueprint_path("ai.rustic.debate-simulator").read_text()
)
STEPS = BLUEPRINT["spec"]["routes"]["steps"]
USER_PROXY = "rustic_ai.core.agents.utils.user_proxy_agent.UserProxyAgent"


def topic_route():
    return [r for r in STEPS if r.get("agent_type") == USER_PROXY][0]


def fact_check_route():
    return [r for r in STEPS if (r.get("agent") or {}).get("name") == "Fact Checker Agent"][0]


def new_debate_state(message_id, topic, previous_claims):
    update = Jsonata(topic_route()["guild_state_update"]["state_update"]).evaluate(
        {
            "origin": {"id": message_id},
            "guild_state": {"claims": previous_claims},
            "untransformed": {"payload": {"messages": [{"content": [{"text": topic}]}]}},
        }
    )
    return update


def check(guild_state, text):
    route = fact_check_route()
    data = {"payload": {"text": text}, "guild_state": guild_state, "untransformed": {"payload": {"text": text}}}
    shown = Jsonata(route["transformer"]["handler"]).evaluate(data)
    state = {**guild_state, **Jsonata(route["guild_state_update"]["state_update"]).evaluate(data)}
    return shown, state


class DebateBlueprintRoutesTest(unittest.TestCase):
    def test_a_new_topic_starts_an_empty_list_of_checks(self):
        update = new_debate_state(101, "Is space exploration worth its cost?", ["old claim"])
        self.assertEqual(update["claims"], [])
        self.assertEqual(update["debate_id"], "101")
        self.assertEqual(update["user_query"], "Is space exploration worth its cost?")

    def test_checks_collect_in_one_live_card_per_debate(self):
        state = {**new_debate_state(101, "Topic A", []), "claims": []}
        first, state = check(state, "Check one")
        second, state = check(state, "Check two")
        for shown in (first, second):
            self.assertEqual(shown["format"], "updateMarkdownFormat")
            self.assertEqual(shown["payload"]["updateId"], "fact_checks_101")
            self.assertEqual(shown["payload"]["updateType"], "replace")
            self.assertIs(shown["payload"]["pinToBoard"], True)
        self.assertEqual(first["payload"]["text"], "Check one")
        self.assertEqual(second["payload"]["text"], "Check one<br>Check two")

    def test_a_second_debate_does_not_show_the_first_debates_checks(self):
        state = {**new_debate_state(101, "Topic A", []), "claims": []}
        _, state = check(state, "Topic A check")
        state = {**state, **new_debate_state(202, "Topic B", state["claims"])}
        shown, _ = check(state, "Topic B check")
        self.assertEqual(shown["payload"]["updateId"], "fact_checks_202")
        self.assertEqual(shown["payload"]["text"], "Topic B check")

    def test_welcome_asks_for_a_topic_and_offers_some(self):
        self.assertNotIn("configure", BLUEPRINT["intro_msg"].lower())
        self.assertIn("Choose a topic", BLUEPRINT["intro_msg"])
        self.assertIn("Google Fact Check API key", BLUEPRINT["intro_msg"])
        self.assertEqual(len(BLUEPRINT["starter_prompts"]), 3)



SPEC = BLUEPRINT["spec"]


def rendered_prompts(configuration):
    from rustic_ai.core.guild.builders import _render_json_template

    agents = json.loads(_render_json_template(json.dumps(SPEC["agents"]), configuration))
    return {
        agent["id"]: agent["properties"]["default_system_prompt"]
        for agent in agents
        if "default_system_prompt" in agent["properties"]
    }


class DebaterProfileTest(unittest.TestCase):
    def test_profiles_are_optional_advanced_multiline_fields(self):
        schema = SPEC["configuration_schema"]
        for field in ("actor_1_profile", "actor_2_profile"):
            prop = schema["properties"][field]
            self.assertNotIn(field, schema["required"])
            self.assertEqual(SPEC["configuration"][field], prop["default"])
            self.assertEqual(prop["x-rustic-field"], {"advanced": True, "multiline": True})

    def test_defaults_are_a_futurist_and_a_philosopher(self):
        # Two perspectives rather than real people, each with a persona the user can edit.
        props = SPEC["configuration_schema"]["properties"]
        self.assertEqual((props["actor_1"]["default"], props["actor_2"]["default"]), ("Futurist", "Philosopher"))
        self.assertEqual((SPEC["configuration"]["actor_1"], SPEC["configuration"]["actor_2"]),
                         ("Futurist", "Philosopher"))
        self.assertIn("emerging possibilities", props["actor_1_profile"]["default"])
        self.assertIn("fundamental assumptions", props["actor_2_profile"]["default"])
        prompts = rendered_prompts(SPEC["configuration"])
        self.assertIn("Your profile: Explore emerging possibilities", prompts["actor_1_agent"])
        self.assertIn("Your profile: Question fundamental assumptions", prompts["actor_2_agent"])

    def test_a_profile_reaches_only_its_debater(self):
        configuration = dict(SPEC["configuration"], actor_1="Ada Lovelace", actor_2="Charles Babbage",
                             actor_2_profile="")
        configuration["actor_1_profile"] = 'Speaks only in rhyming couplets.\nQuotes "poetical science".'
        prompts = rendered_prompts(configuration)
        self.assertIn(
            'Your profile: Speaks only in rhyming couplets.\nQuotes "poetical science".',
            prompts["actor_1_agent"],
        )
        self.assertNotIn("Your profile", prompts["actor_2_agent"])
        for prompt in prompts.values():
            self.assertIn("**Belief:**", prompt)

    def test_an_empty_profile_leaves_the_prompt_unchanged(self):
        configuration = dict(SPEC["configuration"], actor_1="Ada Lovelace", actor_2="Charles Babbage",
                             actor_1_profile="", actor_2_profile="")
        prompts = rendered_prompts(configuration)
        self.assertTrue(
            prompts["actor_1_agent"].startswith(
                "You are Ada Lovelace. You are participating in a debate against Charles Babbage. "
                "The topic will be provided by the user. \n\nYou are an expert AI Debater Agent"
            )
        )
        self.assertNotIn("Your profile", prompts["actor_2_agent"])

    def test_description_says_fact_checking_is_optional(self):
        # Claims are checked only when a Google Fact Check API key is added; launch asks for the key.
        self.assertIn("optional fact-checking", BLUEPRINT["description"])


if __name__ == "__main__":
    unittest.main()
