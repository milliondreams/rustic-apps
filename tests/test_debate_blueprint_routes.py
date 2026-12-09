"""Route tests for the Debate Simulator app's packed blueprint (apps/debate-simulator)."""

import json
from pathlib import Path
import unittest

from jsonata import Jsonata

from blueprints import blueprint_path, load_package_file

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

    def test_welcome_says_the_first_message_starts_the_debate(self):
        # A message sent during a debate starts a second one sharing its state, so the
        # intro asks to wait for the debate to finish.
        intro = BLUEPRINT["intro_msg"]
        self.assertIn("your first message starts the debate", intro)
        self.assertIn("Wait for the debate to finish before sending a new topic", intro)


def debater_routes(actor):
    return [r for r in STEPS if (r.get("agent") or {}).get("name") == "{{ %s }}" % actor]


CHAT_REQUEST = "rustic_ai.core.guild.agent_ext.depends.llm.models.ChatCompletionRequest"
HISTORY_STORE = "rustic_ai.llm_agent.memories.history_memories_store.HistoryBasedMemoriesStore"


def opponent_route(actor):
    return [r for r in debater_routes(actor) if (r.get("destination") or {}).get("topics", "").startswith("debate_actor_")][0]


class DebateTurnsTest(unittest.TestCase):
    def test_a_turn_goes_to_the_opponent_as_said_with_the_debate_so_far(self):
        # The debaters' history stores build the debate from the chain.
        for actor in ("actor_1", "actor_2"):
            route = opponent_route(actor)
            shown = Jsonata(route["transformer"]["handler"]).evaluate(
                {"payload": {"choices": [{"message": {"content": "Machines only remix."}}]}}
            )
            self.assertEqual(shown["format"], CHAT_REQUEST)
            self.assertEqual(shown["payload"]["messages"], [{"role": "user", "content": "Machines only remix."}])
            self.assertEqual(shown["enrich_with_history"], 16)

    def test_each_debater_recalls_the_debate_from_the_chain(self):
        debaters = [a for a in BLUEPRINT["spec"]["agents"] if a["class_name"].endswith(".LLMAgent")]
        self.assertEqual(len(debaters), 2)
        for agent in debaters:
            props = agent["properties"]
            (store,) = props["llm_request_wrappers"]
            self.assertEqual(store["kind"], HISTORY_STORE)
            self.assertTrue(store["since_user_message"])
            self.assertTrue(store["merge_consecutive"])
            self.assertTrue(props["keep_repeated_messages"])

    def test_each_debater_takes_five_turns_and_the_second_has_the_last_word(self):
        # Debater 2's replies go to debater 1 only four times: a fifth would make debater 1
        # reply a sixth time, with no route left to show it.
        self.assertEqual(opponent_route("actor_1")["destination"]["topics"], "debate_actor_2")
        self.assertEqual(opponent_route("actor_1")["route_times"], 5)
        self.assertEqual(opponent_route("actor_2")["destination"]["topics"], "debate_actor_1")
        self.assertEqual(opponent_route("actor_2")["route_times"], 4)
        for actor in ("actor_1", "actor_2"):
            others = [r for r in debater_routes(actor) if r is not opponent_route(actor)]
            self.assertEqual(len(others), 2)
            self.assertEqual({r["route_times"] for r in others}, {5})


# Route 01 is read from apps/ rather than the packed blueprint, so it is tested as written.
APP = Path(__file__).resolve().parents[1] / "apps" / "debate-simulator" / "blueprint"
BELIEF_ROUTE = "routes/01-actor-1-chatcompletionresponse.jsonata"
TEXT_FORMAT = "rustic_ai.core.ui_protocol.types.TextFormat"


def belief(content):
    """What route 01 sends the fact checker for a debater's reply, or None when it sends nothing."""
    handler = (APP / BELIEF_ROUTE).read_text()
    return Jsonata(handler).evaluate({"payload": {"choices": [{"message": {"content": content}}]}})


class BeliefRouteTest(unittest.TestCase):
    def assert_claim(self, content, claim):
        self.assertEqual(belief(content), {"format": TEXT_FORMAT, "payload": {"text": claim}})

    def test_both_debaters_use_the_belief_route(self):
        self.assertEqual((APP / "routes.yaml").read_text().count(f"!code {BELIEF_ROUTE}"), 2)

    def test_the_marker_the_prompt_asks_for(self):
        self.assert_claim("Machines only remix.\n\n**Belief:** Creativity needs intent.", "Creativity needs intent.")

    def test_a_plain_marker_at_the_start_of_a_line(self):
        self.assert_claim("Machines only remix.\nBelief: Creativity needs intent.", "Creativity needs intent.")

    def test_a_claim_inside_the_bold(self):
        self.assert_claim("Machines only remix.\n**Belief: Creativity needs intent.**", "Creativity needs intent.")

    def test_a_marker_in_any_case(self):
        self.assert_claim("Machines only remix.\n**belief:** Creativity needs intent.", "Creativity needs intent.")
        self.assert_claim("Machines only remix.\nBELIEF: Creativity needs intent.", "Creativity needs intent.")

    def test_a_marker_in_a_bullet(self):
        self.assert_claim("Machines only remix.\n- **Belief:** Creativity needs intent.", "Creativity needs intent.")
        self.assert_claim("Machines only remix.\n* Belief: Creativity needs intent.", "Creativity needs intent.")

    def test_a_bold_marker_at_the_end_of_a_paragraph(self):
        self.assert_claim("Machines only remix. **Belief:** Creativity needs intent.", "Creativity needs intent.")

    def test_the_last_marker_wins(self):
        self.assert_claim("**Belief:** An early draft.\nMore argument.\n**Belief:** The final claim.", "The final claim.")

    def test_belief_in_a_sentence_is_not_a_claim(self):
        self.assertIsNone(belief("My opponent holds a belief: that machines can feel. They cannot."))

    def test_no_marker_sends_nothing(self):
        self.assertIsNone(belief("Machines only remix."))
        self.assertIsNone(belief("Machines only remix.\n**Belief:**"))

    def test_a_reply_with_no_text_sends_nothing(self):
        self.assertIsNone(belief(None))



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
    def test_profiles_are_optional_multiline_fields_shown_with_their_debater(self):
        # The persona defines the debater, so it isn't behind "More settings".
        schema = SPEC["configuration_schema"]
        for field in ("actor_1_profile", "actor_2_profile"):
            prop = schema["properties"][field]
            self.assertNotIn(field, schema["required"])
            self.assertEqual(SPEC["configuration"][field], prop["default"])
            self.assertEqual(prop["title"], "Persona")
            self.assertEqual(prop["x-rustic-field"], {"multiline": True})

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

    def test_debaters_take_opposite_sides_and_invent_no_facts(self):
        prompts = rendered_prompts(SPEC["configuration"])
        for prompt in prompts.values():
            self.assertIn("Argue against your opponent's side and never switch sides.", prompt)
            self.assertIn("Don't invent statistics, quotations or sources. When you aren't sure of a fact, "
                          "argue from reasoning instead.", prompt)
            self.assertIn("Don't hedge or overly qualify. Granting a point plainly is not hedging.", prompt)
            self.assertIn("If your turn makes no factual claim, give its main premise instead; "
                          "never a figure you didn't state in the turn.", prompt)
        side = "On your opening turn, say in your first sentence which side of the topic you take."
        self.assertIn(side, prompts["actor_1_agent"])
        self.assertNotIn(side, prompts["actor_2_agent"])

    def test_description_says_fact_checking_is_optional(self):
        # Claims are checked only when a Google Fact Check API key is added; launch asks for the key.
        self.assertIn("optional fact-checking", BLUEPRINT["description"])


class LaunchFormTest(unittest.TestCase):
    def test_each_debater_has_a_section_titled_by_role(self):
        schema = SPEC["configuration_schema"]
        self.assertEqual(
            schema["x-rustic-layout"]["sections"],
            [{"id": "actor_1_agent", "title": "First debater"}, {"id": "actor_2_agent", "title": "Second debater"}],
        )
        props = schema["properties"]
        for n, other in ((1, 2), (2, 1)):
            self.assertEqual(props[f"actor_{n}"]["title"], "Name")
            self.assertEqual(props[f"actor_{n}_agent_llm"]["title"], "Model")
            self.assertEqual(props[f"actor_{n}_agent_llm"]["x-rustic-profile"]["target"]["agent_id"], f"actor_{n}_agent")
            # The name also appears in the other debater's prompt and in routes, so its
            # section is set rather than inferred.
            self.assertEqual(
                props[f"actor_{n}"]["x-rustic-field"], {"agent": f"actor_{n}_agent", "different_from": f"actor_{other}"}
            )

    def test_names_are_short_and_not_empty(self):
        props = SPEC["configuration_schema"]["properties"]
        for field in ("actor_1", "actor_2"):
            self.assertEqual((props[field]["minLength"], props[field]["maxLength"]), (1, 64))


MANIFEST = load_package_file("ai.rustic.debate-simulator", "manifest.json")


class LaunchPresetsTest(unittest.TestCase):
    def presets(self):
        return MANIFEST["blueprint"]["launch_presets"]

    def test_the_dialog_asks_what_to_do_and_recommends_a_trial(self):
        self.assertEqual(MANIFEST["blueprint"]["launch_question"], "What would you like to do?")
        self.assertEqual(
            [p["id"] for p in self.presets()], ["put-on-trial", "ethical-dilemma", "head-and-heart", "test-belief"]
        )
        self.assertEqual([p["id"] for p in self.presets() if p.get("recommended")], ["put-on-trial"])

    def test_presets_set_two_different_names_and_two_personas(self):
        props = SPEC["configuration_schema"]["properties"]
        for preset in self.presets():
            values = preset["values"]
            self.assertEqual(set(values), {"actor_1", "actor_2", "actor_1_profile", "actor_2_profile"}, preset["id"])
            self.assertNotEqual(values["actor_1"].strip(), values["actor_2"].strip())
            self.assertNotIn("ask", preset)
            self.assertLessEqual(len(preset["title"]), 40)
            self.assertLessEqual(len(preset["summary"]), 80)
            for field in ("actor_1_profile", "actor_2_profile"):
                self.assertTrue(values[field].strip())
                self.assertLessEqual(len(values[field]), props[field]["maxLength"])
            prompts = rendered_prompts(dict(SPEC["configuration"], **values))
            self.assertIn("Your profile: " + values["actor_1_profile"], prompts["actor_1_agent"])
            self.assertIn("Your profile: " + values["actor_2_profile"], prompts["actor_2_agent"])

    def test_no_persona_needs_memory_or_sources(self):
        # A debater sees only its opponent's last turn and the topic, and has no documents.
        for preset in self.presets():
            for field in ("actor_1_profile", "actor_2_profile"):
                text = preset["values"][field].lower()
                for phrase in ("evidence", "documented", "new argument", "not yet answered", "hasn't answered"):
                    self.assertNotIn(phrase, text, preset["id"])


if __name__ == "__main__":
    unittest.main()
