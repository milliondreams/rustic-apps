"""Executable routing tests for the Multi-LLM app's packed blueprint (apps/multi-llm)."""

import json
from pathlib import Path
import unittest

from jsonata import Jsonata

from blueprints import blueprint_path


BLUEPRINT_PATH = blueprint_path("ai.rustic.multi-llm")
BLUEPRINT = json.loads(BLUEPRINT_PATH.read_text())
SPEC = BLUEPRINT["spec"]
AGENTS = {agent["id"]: agent for agent in BLUEPRINT["spec"]["agents"]}
ROUTES = BLUEPRINT["spec"]["routes"]["steps"]
LLM_AGENT = "rustic_ai.llm_agent.llm_agent.LLMAgent"
USER_PROXY = "rustic_ai.core.agents.utils.user_proxy_agent.UserProxyAgent"
GUILD_MANAGER = "rustic_ai.forge.agents.system.guild_manager_agent.GuildManagerAgent"
CHAT_REQUEST = "rustic_ai.core.guild.agent_ext.depends.llm.models.ChatCompletionRequest"
CHAT_ERROR = "rustic_ai.core.guild.agent_ext.depends.llm.models.ChatCompletionError"
CHAT_RESPONSE = "rustic_ai.core.guild.agent_ext.depends.llm.models.ChatCompletionResponse"
FORM_RESPONSE = "rustic_ai.core.ui_protocol.types.FormResponse"
LAUNCH_RESPONSE = "rustic_ai.core.agents.system.models.AgentLaunchResponse"
CONFLICT_RESPONSE = "rustic_ai.core.agents.system.models.ConflictResponse"
ERROR_MESSAGE = "rustic_ai.core.agents.commons.message_formats.ErrorMessage"
LAUNCH_RESULT = "rustic_ai.core.agents.system.launch.AgentLaunchResult"
LLM_PROCESSORS = ("invoke_llm", "invoke_llm_with_attachments")
QUEUE_MEMORY = {"kind": "rustic_ai.llm_agent.memories.queue_memories_store.QueueBasedMemoriesStore", "memory_size": 36}
MODEL_TEMPLATE = "{{#dynamic_models}}{{#display_name}}{{display_name}}{{/display_name}}{{^display_name}}{{#key}}{{key}}{{/key}}{{^key}}{{.}}{{/key}}{{/display_name}}|||{{/dynamic_models}}"
MODEL_CHOICES = "Gemma 4 E2B|||Qwen 3.5 0.8B Starter"
USER_SOCKET = {"id": "user_socket:rohit", "name": "rohit"}
USER_TOPIC = "user_notifications:rohit"


def matching_route(message_format, agent_type):
    matches = [
        route
        for route in ROUTES
        if route.get("agent_type") == agent_type
        and route.get("message_format") == message_format
    ]
    if len(matches) != 1:
        raise AssertionError(
            f"Expected one {agent_type} route for {message_format}; got {len(matches)}"
        )
    return matches[0]


def rendered_expression(expression):
    return expression.replace(MODEL_TEMPLATE, MODEL_CHOICES)


def evaluate(route, payload, sender=None, origin_sender=None):
    data = {
        "payload": payload,
        "sender": sender or {"id": "model-agent-1", "name": "Model 1"},
        "topics": "source",
        "priority": 4,
        "format": route["message_format"],
    }
    transformer = route.get("transformer")
    if transformer:
        expression = transformer.get("handler") or transformer.get("expression")
        input_data = (
            {**data, "origin": {"sender": origin_sender or USER_SOCKET}}
            if transformer.get("handler")
            else payload
        )
        result = Jsonata(rendered_expression(expression)).evaluate(input_data)
        if result is not None:
            data = {**data, **result} if transformer.get("handler") else {**data, "payload": result}
    if route.get("destination"):
        data["topics"] = route["destination"]["topics"]
    if route.get("process_status"):
        data["process_status"] = route["process_status"]
    return data


def chat_request(text):
    return {
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": text}]}
        ]
    }


def error_payload(status_code, message="provider failure", body=None):
    return {
        "status_code": status_code,
        "message": message,
        "response": "PRIVATE PROVIDER RESPONSE",
        "model": "provider/model",
        "request_messages": [{"role": "user", "content": "PRIVATE ORIGINAL PROMPT"}],
        "body": body,
    }


def content(result):
    return result["payload"]["choices"][0]["message"]["content"]


def accepts(agent_id, recipients, text="ordinary question", processor="invoke_llm", payload=None):
    predicate = AGENTS[agent_id]["predicates"][processor]
    return Jsonata(predicate["expression"]).evaluate(
        {
            "message": {
                "recipient_list": recipients,
                "payload": payload or chat_request(text),
            },
            "agent_state": {},
            "guild_state": {},
        }
    )


def file_part(name="notes.txt"):
    return {"type": "file_url", "file_url": {"url": f"files/{name}", "name": name}}


class MultiLlmBlueprintRouteTest(unittest.TestCase):
    def test_blueprint_version_spec_and_jsonata(self):
        from rustic_ai.core.guild.dsl import GuildSpec

        GuildSpec.model_validate(json.loads(json.dumps(BLUEPRINT["spec"])))
        for agent in AGENTS.values():
            for predicate in agent["predicates"].values():
                Jsonata(predicate["expression"])
        for route in ROUTES:
            transformer = route.get("transformer") or {}
            expression = transformer.get("handler") or transformer.get("expression")
            if expression:
                Jsonata(expression)

    def test_launch_form_requires_both_models(self):
        # Left empty, both agents would take the one app or organization
        # default and the chat would compare a model with itself.
        schema = SPEC["configuration_schema"]
        self.assertEqual(
            schema["required"],
            [
                "model_1",
                "model_2",
                "model_1_name",
                "model_1_system_prompt",
                "model_2_name",
                "model_2_system_prompt",
            ],
        )
        self.assertNotIn("dynamic_models", schema["required"])
        for field in ("model_1", "model_2", "dynamic_models"):
            self.assertIn(field, schema["properties"])
            self.assertNotIn("default", schema["properties"][field])
        for n in ("1", "2"):
            picker = schema["properties"][f"model_{n}"]
            self.assertEqual(picker["title"], "Model")
            self.assertEqual(picker["description"], "The model this agent uses.")
            self.assertEqual(picker["x-rustic-profile"]["target"]["agent_id"], f"model-agent-{n}")

    def test_launch_form_is_grouped_by_model(self):
        schema = SPEC["configuration_schema"]
        layout = schema["x-rustic-layout"]
        sections = {section["id"]: section for section in layout["sections"]}
        self.assertEqual(
            [(section["id"], section["title"]) for section in layout["sections"]],
            [
                ("model-agent-1", "First model"),
                ("model-agent-2", "Second model"),
                ("models_to_add_later", "Models to add later"),
            ],
        )
        for n in ("1", "2"):
            # The model comes first: the name follows it until edited.
            self.assertEqual(
                sections[f"model-agent-{n}"]["fields"],
                [f"model_{n}", f"model_{n}_name", f"model_{n}_system_prompt"],
            )
            self.assertIn(f"model-agent-{n}", AGENTS)
        self.assertEqual(sections["models_to_add_later"]["fields"], ["dynamic_models"])
        self.assertEqual(layout["order"], ["model-agent-1", "model-agent-2", "models_to_add_later"])
        self.assertEqual(layout["collapsed"], ["models_to_add_later"])
        self.assertNotIn("expanded", layout)
        dynamic = schema["properties"]["dynamic_models"]
        self.assertEqual(dynamic["title"], "Models")
        self.assertEqual(dynamic["x-rustic-field"], {"section": "models_to_add_later"})
        for n in ("1", "2"):
            self.assertEqual(schema["properties"][f"model_{n}_name"]["title"], "Name")
            prompt = schema["properties"][f"model_{n}_system_prompt"]
            self.assertEqual(prompt["title"], "Instructions")
            self.assertEqual(prompt["x-rustic-field"], {"multiline": True})

    def test_static_models_accept_broadcasts_and_matching_recipients(self):
        model_1 = {"id": "model-agent-1", "name": "Model 1"}
        model_2 = {"id": "model-agent-2", "name": "Model 2"}
        dynamic = {"id": "dynamic-model-123", "name": "Reviewer"}
        cases = [
            ([], True, True),
            ([model_1], True, False),
            ([model_2], False, True),
            ([model_1, model_2], True, True),
            ([dynamic], False, False),
        ]
        for processor in LLM_PROCESSORS:
            for recipients, expected_1, expected_2 in cases:
                self.assertEqual(accepts("model-agent-1", recipients, processor=processor), expected_1)
                self.assertEqual(accepts("model-agent-2", recipients, processor=processor), expected_2)

    def test_add_agent_command_is_not_sent_to_static_models(self):
        for processor in LLM_PROCESSORS:
            self.assertFalse(accepts("model-agent-1", [], "/add-agent", processor))
            self.assertFalse(accepts("model-agent-2", [], " /add-agent ", processor))

    def test_static_models_answer_a_message_that_is_only_an_attachment(self):
        only_file = {"messages": [{"role": "user", "content": [file_part()]}]}
        text_after_file = {
            "messages": [{"role": "user", "content": [file_part(), {"type": "text", "text": "Summarize it"}]}]
        }
        plain = {"messages": [{"role": "user", "content": "A plain string question"}]}
        empty = {"messages": [{"role": "user", "content": [{"type": "text", "text": "   "}]}]}
        for processor in LLM_PROCESSORS:
            for agent_id in ("model-agent-1", "model-agent-2"):
                self.assertTrue(accepts(agent_id, [], processor=processor, payload=only_file))
                self.assertTrue(accepts(agent_id, [], processor=processor, payload=text_after_file))
                self.assertTrue(accepts(agent_id, [], processor=processor, payload=plain))
                self.assertFalse(accepts(agent_id, [], processor=processor, payload=empty))
            other = {"id": "model-agent-2", "name": "Model 2"}
            self.assertFalse(accepts("model-agent-1", [other], processor=processor, payload=only_file))

    def test_command_returns_typed_form_with_configured_model_choices(self):
        route = matching_route(CHAT_REQUEST, USER_PROXY)
        result = evaluate(route, chat_request(" /add-agent "))
        # The user proxy drops broadcasts it sent itself, so the form goes to the requesting user.
        self.assertEqual(result["topics"], USER_TOPIC)
        self.assertEqual(result["process_status"], "completed")
        self.assertEqual(result["format"], "rustic_ai.core.ui_protocol.types.FormFormat")
        schema = result["payload"]["schema"]
        self.assertEqual(schema["required"], ["name", "model", "system_prompt"])
        self.assertEqual(schema["properties"]["model"]["enum"], MODEL_CHOICES.split("|||"))
        self.assertEqual(schema["properties"]["name"]["maxLength"], 64)
        self.assertEqual(schema["properties"]["system_prompt"]["maxLength"], 4000)

    def test_command_without_models_says_how_to_get_them(self):
        # dynamic_models is optional: with none picked, the form would offer
        # a free-text model that route 01 always refuses.
        route = matching_route(CHAT_REQUEST, USER_PROXY)
        expression = route["transformer"]["handler"].replace(MODEL_TEMPLATE, "")
        data = {"payload": chat_request(" /add-agent "), "origin": {"sender": USER_SOCKET}}
        result = Jsonata(expression).evaluate(data)
        self.assertEqual(result["topics"], USER_TOPIC)
        self.assertEqual(result["format"], CHAT_RESPONSE)
        self.assertEqual(
            content(result),
            "No models were enabled for /add-agent when this chat started. "
            "Start a new chat and pick some under 'Models to add later'.",
        )
        self.assertEqual(
            SPEC["configuration_schema"]["x-rustic-layout"]["sections"][2]["title"], "Models to add later"
        )

    def test_real_renderer_without_models_gives_the_message(self):
        from rustic_ai.core.guild.builders import _render_json_template

        configuration = dict(SPEC["configuration"])
        self.assertNotIn("dynamic_models", configuration)
        routes = json.loads(_render_json_template(json.dumps(SPEC["routes"]["steps"]), configuration))
        route = [r for r in routes if r.get("agent_type") == USER_PROXY and r["message_format"] == CHAT_REQUEST][0]
        data = {"payload": chat_request("/add-agent"), "origin": {"sender": USER_SOCKET}}
        result = Jsonata(route["transformer"]["handler"]).evaluate(data)
        self.assertEqual(result["format"], CHAT_RESPONSE)
        self.assertIn("No models were enabled", content(result))

    def test_form_falls_back_to_the_broadcast_without_a_user_socket(self):
        route = matching_route(CHAT_REQUEST, USER_PROXY)
        result = evaluate(
            route, chat_request("/add-agent"), origin_sender={"id": "test-client", "name": "Test"}
        )
        self.assertEqual(result["topics"], "user_message_broadcast")

    def test_real_renderer_offers_model_names(self):
        from rustic_ai.core.guild.builders import _render_json_template

        # Forge gives the template each selected profile with its name.
        configuration = dict(BLUEPRINT["spec"]["configuration"])
        configuration["dynamic_models"] = [
            {"key": "llm", "display_name": "Gemma 4 E2B"},
            {"key": "llm_local_qwen3_5_0_8b", "display_name": "Qwen 3.5 0.8B Starter"},
        ]
        routes = json.loads(
            _render_json_template(json.dumps(BLUEPRINT["spec"]["routes"]["steps"]), configuration)
        )
        route = [r for r in routes if r.get("agent_type") == USER_PROXY and r["message_format"] == CHAT_REQUEST][0]
        data = {"payload": chat_request("/add-agent"), "origin": {"sender": USER_SOCKET}}
        result = Jsonata(route["transformer"]["handler"]).evaluate(data)
        self.assertEqual(
            result["payload"]["schema"]["properties"]["model"]["enum"],
            ["Gemma 4 E2B", "Qwen 3.5 0.8B Starter"],
        )

    def test_form_lists_the_models_by_name_whatever_order_they_were_chosen_in(self):
        route = matching_route(CHAT_REQUEST, USER_PROXY)
        cases = [
            ("zeta|||Alpha|||beta", ["Alpha", "beta", "zeta"]),
            ("Qwen 3.5 0.8B Starter", ["Qwen 3.5 0.8B Starter"]),
        ]
        for choices, expected in cases:
            expression = route["transformer"]["handler"].replace(MODEL_TEMPLATE, choices)
            data = {"payload": chat_request("/add-agent"), "origin": {"sender": USER_SOCKET}}
            result = Jsonata(expression).evaluate(data)
            self.assertEqual(result["payload"]["schema"]["properties"]["model"]["enum"], expected)

    def test_real_renderer_preserves_json_sensitive_system_prompts(self):
        from rustic_ai.core.guild.builders import _render_json_template

        configuration = dict(BLUEPRINT["spec"]["configuration"])
        configuration["model_1_system_prompt"] = (
            'Review R&D <plans>, preserve "quoted" text, and read C:\\models\\new.\n'
            "Then answer clearly."
        )
        configuration["dynamic_models"] = MODEL_CHOICES.split("|||")

        rendered_agents = json.loads(
            _render_json_template(json.dumps(BLUEPRINT["spec"]["agents"]), configuration)
        )
        self.assertEqual(
            rendered_agents[0]["properties"]["default_system_prompt"],
            configuration["model_1_system_prompt"],
        )

    def test_non_command_does_not_open_form(self):
        route = matching_route(CHAT_REQUEST, USER_PROXY)
        result = evaluate(route, chat_request("Compare these approaches"))
        self.assertEqual(result["topics"], "source")
        self.assertEqual(result["format"], CHAT_REQUEST)

    def test_valid_form_creates_named_tagged_agent_without_an_id(self):
        route = matching_route(FORM_RESPONSE, USER_PROXY)
        result = evaluate(
            route,
            {"data": {"name": "Skeptical Reviewer", "model": "Gemma 4 E2B", "system_prompt": "Challenge every assumption."}},
        )
        self.assertEqual(result["topics"], "system_topic")
        self.assertEqual(result["format"], "rustic_ai.core.agents.system.models.AgentLaunchRequest")
        self.assertEqual(result["process_status"], "running")
        request = result["payload"]
        self.assertNotIn("id", request["agent_spec"])
        self.assertEqual(request["agent_spec"]["name"], "Skeptical Reviewer")
        self.assertEqual(request["agent_spec"]["properties"]["default_system_prompt"], "Challenge every assumption.")
        self.assertTrue(request["agent_spec"]["act_only_when_tagged"])
        # The guild manager matches a selector by profile key, name or alias.
        self.assertEqual(request["dependency_selections"]["llm"]["selector"], "Gemma 4 E2B")

        from rustic_ai.core.agents.system.models import AgentLaunchRequest

        first = AgentLaunchRequest.model_validate(request)
        second_request = first.model_dump(mode="json")
        second_request["agent_spec"].pop("id")
        second_request["agent_spec"]["name"] = "Creative Reviewer"
        second = AgentLaunchRequest.model_validate(second_request)
        self.assertNotEqual(first.agent_spec.id, second.agent_spec.id)
        self.assertEqual(first.dependency_selections, second.dependency_selections)

    def test_invalid_or_unapproved_form_fails_closed(self):
        route = matching_route(FORM_RESPONSE, USER_PROXY)
        cases = [
            {"name": "", "model": "Gemma 4 E2B", "system_prompt": "Valid"},
            {"name": "Reviewer", "model": "Unapproved Model", "system_prompt": "Valid"},
            {"name": "Reviewer", "model": "Gemma 4 E2B", "system_prompt": ""},
            {"name": "x" * 65, "model": "Gemma 4 E2B", "system_prompt": "Valid"},
            {"name": "Reviewer", "model": "Gemma 4 E2B", "system_prompt": "x" * 4001},
        ]
        for submitted in cases:
            result = evaluate(route, {"data": submitted})
            self.assertEqual(result["topics"], USER_TOPIC)
            self.assertEqual(result["format"], CHAT_RESPONSE)
            self.assertEqual(result["process_status"], "error")
            self.assertIn("submitted name, model, or instructions were invalid", content(result))

    def test_analyser_and_splitter_are_removed(self):
        self.assertEqual(set(AGENTS), {"model-agent-1", "model-agent-2"})
        schema = BLUEPRINT["spec"]["configuration_schema"]
        self.assertNotIn("analyser_model", schema["properties"])
        self.assertNotIn("classifier_agent_filesystem", schema["properties"])

    def test_static_system_prompts_are_launch_configuration(self):
        configuration = BLUEPRINT["spec"]["configuration"]
        schema = BLUEPRINT["spec"]["configuration_schema"]
        for number in (1, 2):
            key = f"model_{number}_system_prompt"
            self.assertIn(key, schema["required"])
            self.assertEqual(schema["properties"][key]["default"], configuration[key])
            self.assertEqual(AGENTS[f"model-agent-{number}"]["properties"]["default_system_prompt"], "{{" + key + "}}")

    def test_every_static_model_uses_bounded_text_continuation(self):
        from rustic_ai.llm_agent.llm_agent_conf import LLMAgentConfig

        expected = {
            "kind": "rustic_ai.llm_agent.completion_controllers.TextContinuationController",
            "max_continuations": 3,
            "combined_max_characters": 64000,
        }
        for number in (1, 2):
            properties = AGENTS[f"model-agent-{number}"]["properties"]
            self.assertEqual(properties["max_retries"], 0)
            self.assertEqual(properties["completion_controller"], expected)
            LLMAgentConfig.model_validate(properties)

    def test_dynamic_models_use_the_same_bounded_text_continuation(self):
        from rustic_ai.llm_agent.llm_agent_conf import LLMAgentConfig

        route = matching_route(FORM_RESPONSE, USER_PROXY)
        result = evaluate(
            route,
            {"data": {"name": "Reviewer", "model": MODEL_CHOICES.split("|||")[0], "system_prompt": "Review independently."}},
        )
        properties = result["payload"]["agent_spec"]["properties"]
        self.assertEqual(properties["max_retries"], 0)
        self.assertEqual(
            properties["completion_controller"],
            {
                "kind": "rustic_ai.llm_agent.completion_controllers.TextContinuationController",
                "max_continuations": 3,
                "combined_max_characters": 64000,
            },
        )
        self.assertEqual(properties["llm_request_wrappers"], [QUEUE_MEMORY])
        self.assertIs(properties["keep_repeated_messages"], True)
        self.assertEqual(
            result["payload"]["agent_spec"]["description"], "Added in the chat; answers when tagged. Uses Gemma 4 E2B."
        )
        LLMAgentConfig.model_validate(properties)

    def test_each_model_keeps_its_own_conversation(self):
        # The message chain mixes the models' answers; each agent remembers
        # only its own questions and answers instead.
        from rustic_ai.llm_agent.llm_agent_conf import LLMAgentConfig

        self.assertNotIn("conversation_history_size", SPEC.get("properties") or {})
        for number in (1, 2):
            properties = AGENTS[f"model-agent-{number}"]["properties"]
            self.assertEqual(properties["llm_request_wrappers"], [QUEUE_MEMORY])
            # Nothing in the store repeats, so a repeated question is the user's own.
            self.assertIs(properties["keep_repeated_messages"], True)
            LLMAgentConfig.model_validate(properties)
        self.assertNotIn("HistoryBasedMemoriesStore", json.dumps(SPEC))

    def test_agent_descriptions_are_plain(self):
        self.assertEqual(AGENTS["model-agent-1"]["description"], "Answers every message with the first model you picked.")
        self.assertEqual(AGENTS["model-agent-2"]["description"], "Answers every message with the second model you picked.")

    def test_copy_explains_command_and_targeting(self):
        self.assertEqual(BLUEPRINT["commands"], ["/add-agent"])
        self.assertIn("`/add-agent`", BLUEPRINT["intro_msg"])
        self.assertIn("both models will respond independently", BLUEPRINT["intro_msg"])
        self.assertIn("Tag an agent by its name", BLUEPRINT["intro_msg"])
        self.assertIn("Models to add later", BLUEPRINT["intro_msg"])
        self.assertNotIn("one of several models", json.dumps(SPEC))
        # The agents may be renamed at launch, and Forge doesn't template intro_msg.
        self.assertNotIn("Model 1", BLUEPRINT["intro_msg"])
        self.assertNotIn("when launching", BLUEPRINT["intro_msg"])

    def test_launch_names_the_static_agents(self):
        from rustic_ai.core.guild.builders import _render_json_template

        schema = SPEC["configuration_schema"]
        for n in ("1", "2"):
            field = f"model_{n}_name"
            prop = schema["properties"][field]
            self.assertIn(field, schema["required"])
            self.assertEqual(prop["default"], f"Model {n}")
            self.assertEqual(SPEC["configuration"][field], f"Model {n}")
            # Same limits as the /add-agent form.
            self.assertEqual((prop["minLength"], prop["maxLength"]), (1, 64))
            self.assertEqual(AGENTS[f"model-agent-{n}"]["name"], "{{" + field + "}}")
            other = "model_2_name" if n == "1" else "model_1_name"
            # The name follows the picked model; Studio copies its display name.
            self.assertEqual(prop["x-rustic-field"], {"default_from": f"model_{n}", "different_from": other})
            for key in (f"model_{n}_system_prompt", field):
                self.assertNotIn("prompt", schema["properties"][key]["description"].lower())

        configuration = dict(SPEC["configuration"], model_1_name='Ada "the critic"', model_2_name="Grace")
        agents = json.loads(_render_json_template(json.dumps(SPEC["agents"]), configuration))
        by_id = {agent["id"]: agent for agent in agents}
        self.assertEqual(by_id["model-agent-1"]["name"], 'Ada "the critic"')
        self.assertEqual(by_id["model-agent-2"]["name"], "Grace")

    def test_manager_success_conflict_and_failure_are_actionable(self):
        starting = evaluate(matching_route(LAUNCH_RESPONSE, GUILD_MANAGER), {"agent_id": "new-id", "agent_name": "Claude", "status_code": 201, "status": "Agent launch requested"})
        self.assertEqual(content(starting), "Starting Claude…")
        unnamed = evaluate(matching_route(LAUNCH_RESPONSE, GUILD_MANAGER), {"agent_id": "new-id", "status_code": 201, "status": "Agent launch requested"})
        self.assertEqual(content(unnamed), "Starting the agent…")
        self.assertNotIn("new-id", content(unnamed))

        conflict = evaluate(matching_route(CONFLICT_RESPONSE, GUILD_MANAGER), {"status_code": 409, "status": "Conflict", "error_field": "name", "message": "PRIVATE NAME"})
        self.assertIn("name is already in use", content(conflict))
        self.assertNotIn("PRIVATE NAME", json.dumps(conflict["payload"]))

        failure = evaluate(matching_route(ERROR_MESSAGE, GUILD_MANAGER), {"error_type": "PRIVATE", "error_message": "PRIVATE DETAIL"})
        self.assertIn("could not be added", content(failure))
        self.assertNotIn("PRIVATE", json.dumps(failure["payload"]))
        self.assertEqual(failure["process_status"], "error")

    def launch_result(self, outcome, failure=None, agent_name="Claude"):
        payload = {"agent_id": "new-id", "agent_name": agent_name, "launch_id": "L1", "outcome": outcome, "failure": failure}
        return evaluate(matching_route(LAUNCH_RESULT, GUILD_MANAGER), payload, sender={"id": "guild#manager_agent", "name": "Manager"})

    @staticmethod
    def launch_failure(reason, labels=(), message="PRIVATE DETAIL"):
        return {
            "launch_id": "L1", "reason": reason, "terminal": True, "lifecycle": "launch_failed",
            "message": message, "at": "2026-01-01T00:00:00+00:00", "source": "guild_manager",
            "missing_credentials": [{"kind": "secret", "key": f"KEY_{i}", "label": label} for i, label in enumerate(labels)],
        }

    def test_launch_outcome_tells_the_chat_when_the_agent_is_ready(self):
        ready = self.launch_result("ready")
        self.assertEqual(content(ready), "Claude is ready. Mention @Claude in your message to chat with it.")
        self.assertEqual(ready["topics"], "user_message_broadcast")
        self.assertEqual(ready["format"], CHAT_RESPONSE)
        self.assertEqual(ready["process_status"], "completed")

    def test_launch_outcome_without_a_name_says_how_to_mention_it(self):
        ready = self.launch_result("ready", agent_name=None)
        self.assertEqual(content(ready), "The agent is ready. Mention it with @ in your message to chat with it.")

    def test_launch_outcome_names_the_missing_keys(self):
        one = self.launch_result("failed", self.launch_failure("credential_missing", ["Anthropic API key"]))
        self.assertEqual(
            content(one),
            "Claude couldn't start: Anthropic API key is missing. Add it from the banner, then retry.",
        )
        self.assertEqual(one["process_status"], "error")
        two = self.launch_result("failed", self.launch_failure("credential_missing", ["Anthropic API key", "Search key"]))
        self.assertEqual(
            content(two),
            "Claude couldn't start: Anthropic API key and Search key are missing. Add them from the banner, then retry.",
        )
        three = self.launch_result("failed", self.launch_failure("credential_missing", ["A", "B", "C"]))
        self.assertIn("A, B and C are missing", content(three))

    def test_other_launch_failures_point_to_the_banner_without_details(self):
        for reason, labels in [("crash_loop", []), ("credential_missing", []), ("credential_rejected", ["Anthropic API key"])]:
            failed = self.launch_result("failed", self.launch_failure(reason, labels))
            self.assertEqual(content(failed), "Claude couldn't start. See the banner for details.")
            self.assertNotIn("PRIVATE", json.dumps(failed["payload"]))
        unnamed = self.launch_result("failed", self.launch_failure("crash_loop"), agent_name=None)
        self.assertEqual(content(unnamed), "The agent couldn't start. See the banner for details.")

    def test_provider_errors_remain_sanitized_and_terminal(self):
        route = matching_route(CHAT_ERROR, LLM_AGENT)
        result = evaluate(route, error_payload(429, "no credits PRIVATE", {"code": "insufficient_quota", "secret": "PRIVATE BODY"}))
        self.assertIn("no available credits", content(result))
        self.assertEqual(result["process_status"], "error")
        self.assertNotIn("PRIVATE", json.dumps(result["payload"]))

    def test_payment_required_shows_the_credits_message(self):
        route = matching_route(CHAT_ERROR, LLM_AGENT)
        result = evaluate(route, error_payload(402, "PRIVATE payment required"))
        self.assertEqual(
            content(result),
            "The selected provider account has no available credits. Add credits or choose another model, then try again.",
        )
        self.assertNotIn("PRIVATE", json.dumps(result["payload"]))

    def test_unreadable_attachment_says_only_text_files_work(self):
        route = matching_route(CHAT_ERROR, LLM_AGENT)
        result = evaluate(route, error_payload(1005, "attachment_read_failed"))
        self.assertEqual(content(result), "Only text files can be attached here.")
        self.assertEqual(result["process_status"], "error")
        other = evaluate(route, error_payload(1005, "The model response could not be completed reliably."))
        self.assertIn("could not complete the request", content(other))

    def test_timeouts_and_connection_failures_have_their_own_messages(self):
        route = matching_route(CHAT_ERROR, LLM_AGENT)
        self.assertIn("timed out", content(evaluate(route, error_payload(1004))))
        self.assertIn("could not be reached", content(evaluate(route, error_payload(1003))))
        for status in (502, 503, 500):
            self.assertIn("could not complete the request", content(evaluate(route, error_payload(status))))

    def test_success_response_route_is_unchanged(self):
        route = matching_route(CHAT_RESPONSE, LLM_AGENT)
        payload = {"choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "Successful answer"}}]}
        result = evaluate(route, payload)
        self.assertEqual(result["topics"], "user_message_broadcast")
        self.assertEqual(result["payload"], payload)
        self.assertEqual(result["process_status"], "completed")


if __name__ == "__main__":
    unittest.main()
