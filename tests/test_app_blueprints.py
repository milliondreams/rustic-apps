"""Checks every app's packed blueprint, registry entries and dependency choices.

They were Rustic Studio's checks of its bundled blueprints
(scripts/blueprint-launch-fields.test.cjs and the blueprint and pin checks of
scripts/credential-catalog.test.cjs) and now run against the apps here:

- launch fields: an LLM chosen at launch isn't overridden, titles are
  readable, every plain value is used, and a field binds only a need its
  agent uses at agent scope (a shared need is bound once, in Studio);
- routes: none sends a message back to its own sender;
- registry entries: structured credential requirements, and the LLMAgent and
  WebSearchAgent pins;
- dependency choices: the defaults Multi-LLM and Uniko Research launch with,
  keyless search by default, and preferred implementations that exist here
  and can satisfy the capabilities an app asks for.

They read build/blueprints and build/packages (make pack blueprints), and
the YAML files here (host/, implementations/, apps/*/registry.yaml).
"""

import json
from pathlib import Path
import re
import unittest

from blueprints import ROOT, app_ids, load_blueprint, load_package_file, load_yaml

LLM_TYPE = "rustic_ai.core.guild.agent_ext.depends.llm.llm.LLM"
LLM_AGENT = "rustic_ai.llm_agent.llm_agent.LLMAgent"
REACT_AGENT = "rustic_ai.llm_agent.react.react_agent.ReActAgent"
WEB_SEARCH_AGENT = "rustic_ai.serpapi.search.WebSearchAgent"
PLATFORM_PREFIXES = ("rustic_ai.core.", "rustic_ai.forge.")
SHARED_SCOPES = {"guild", "org"}


def launch_fields(blueprint):
    return list((blueprint["spec"].get("configuration_schema") or {}).get("properties", {}).items())


def profile_target(prop):
    return (prop.get("x-rustic-profile") or {}).get("target")


def version_tuple(version):
    return tuple(int(part) for part in re.findall(r"\d+", version))


def pinned(package, name):
    """The version a requirement pins exactly, if it names the distribution."""
    match = re.match(r"^([A-Za-z0-9._-]+)(\[[^\]]*\])?==(\S+)$", package or "")
    if not match or match.group(1).lower() != name:
        return None, None
    return match.group(3), match.group(2) or ""


def host_entries():
    return {entry["class_name"]: entry for entry in load_yaml(ROOT / "host/forge-agent-registry.yaml")["entries"]}


def app_registries():
    return {
        path.parent.name: load_yaml(path)["entries"]
        for path in sorted((ROOT / "apps").glob("*/registry.yaml"))
    }


def implementations():
    return {impl["id"]: impl for impl in (load_yaml(p) for p in sorted((ROOT / "implementations").glob("*.yaml")))}


def class_needs(app_id, class_name, host):
    """A class's needs as {key: (type, scopes)}: from the package's catalog for
    an app class, from the host registry for a platform class. None when they
    aren't known (a platform entry without needs)."""
    catalog = load_package_file(app_id, "agents.json")
    if class_name in catalog:
        needs = {}
        for dep in catalog[class_name].get("agent_dependencies") or []:
            scope = "org" if dep.get("org_level") else "guild" if dep.get("guild_level") else "agent"
            _, scopes = needs.get(dep["dependency_key"], (None, set()))
            needs[dep["dependency_key"]] = (dep.get("required_type"), scopes | {scope})
        return needs
    entry = host.get(class_name)
    if entry is None or "needs" not in entry:
        return None
    return {need["key"]: (need.get("type"), set(need.get("scopes") or ["agent"])) for need in entry["needs"] or []}


def stated_needs(manifest):
    """rustic-app.yaml's needs, as {owner: {key: (type, capabilities)}}: a value
    is a type, or a mapping with a type and capabilities."""
    stated = {}
    for owner, needs in (manifest.get("needs") or {}).items():
        for key, value in (needs or {}).items():
            if isinstance(value, dict):
                stated.setdefault(owner, {})[key] = (value.get("type"), list(value.get("capabilities") or []))
            else:
                stated.setdefault(owner, {})[key] = (value, [])
    return stated


class LaunchFields(unittest.TestCase):
    def test_an_llm_chosen_at_launch_is_not_overridden_by_a_model_property(self):
        # LLMAgent passes its `model` property with every request, and the
        # LiteLLM dependency then uses it in place of the chosen profile's model.
        for app_id in app_ids():
            blueprint = load_blueprint(app_id)
            agents = {agent.get("id"): agent for agent in blueprint["spec"]["agents"]}
            for field, prop in launch_fields(blueprint):
                target = profile_target(prop)
                if not target or target.get("kind") != "agent_dependency" or target.get("dependency_key") != "llm":
                    continue
                with self.subTest(app=app_id, field=field):
                    agent = agents.get(target["agent_id"])
                    self.assertIsNotNone(agent, f"{field} targets missing agent {target['agent_id']}")
                    self.assertNotIn("model", agent.get("properties") or {},
                                     f"agent {target['agent_id']} sets a model that overrides {field}")

    def test_launch_field_titles_are_readable_labels(self):
        raw_suffix = re.compile(r" (llm|filesystem|vectorstore|textsplitter|uniko|kb backend|kb_backend)$")
        for app_id in app_ids():
            for field, prop in launch_fields(load_blueprint(app_id)):
                title = prop.get("title") or ""
                with self.subTest(app=app_id, field=field):
                    # The launch dialog shows titles as written; it does not fill templates.
                    self.assertNotIn("{{", title, f"{field} title is a template")
                    self.assertIsNone(raw_suffix.search(title), f"{field} title ends with a raw dependency key")

    def test_every_plain_launch_value_is_used_by_the_guild(self):
        for app_id in app_ids():
            spec = load_blueprint(app_id)["spec"]
            text = json.dumps({"agents": spec.get("agents"), "routes": spec.get("routes"),
                               "properties": spec.get("properties")})
            for field, prop in launch_fields({"spec": spec}):
                if "x-rustic-profile" in prop:
                    continue
                with self.subTest(app=app_id, field=field):
                    self.assertRegex(text, r"\{\{\s*[#^]?\s*" + re.escape(field) + r"\s*\}\}",
                                     f"launch value {field} is never used")

    def test_launch_fields_bind_only_agent_scoped_needs(self):
        # A shared (guild or org scoped) need resolves to one object for every
        # agent only if they are all bound to the same profile, so Forge
        # refuses a launch field that binds one: it is bound once, in Studio.
        host = host_entries()
        unknown = []
        for app_id in app_ids():
            blueprint = load_blueprint(app_id)
            agents = {agent.get("id"): agent for agent in blueprint["spec"]["agents"]}
            for field, prop in launch_fields(blueprint):
                annotation = prop.get("x-rustic-profile") or {}
                target = annotation.get("target") or {}
                if target.get("kind") != "agent_dependency":
                    continue
                with self.subTest(app=app_id, field=field):
                    agent = agents.get(target.get("agent_id"))
                    self.assertIsNotNone(agent, f"{field} targets missing agent {target.get('agent_id')}")
                    key = target["dependency_key"]
                    needs = class_needs(app_id, agent["class_name"], host)
                    if needs is None:
                        unknown.append(f"{app_id}: {field} ({agent['class_name']})")
                        continue
                    if key not in needs:
                        # A plugin need (additional_dependencies) is the agent's own.
                        self.assertIn(key, agent.get("additional_dependencies") or [],
                                      f"{field} binds {key}, which {agent['class_name']} doesn't need")
                        continue
                    need_type, scopes = needs[key]
                    self.assertFalse(scopes & SHARED_SCOPES,
                                     f"{field} binds {key}, which {agent['class_name']} uses at "
                                     f"{sorted(scopes)} scope; bind it in Studio, not at launch")
                    self.assertEqual(annotation.get("required_type"), need_type, field)
        if unknown:
            self.skipTest("platform entries in host/forge-agent-registry.yaml have no needs: " + "; ".join(unknown))

    def test_blueprints_bind_no_dependencies(self):
        # Bindings are made in Studio; an app names preferred_implementation instead.
        for app_id in app_ids():
            spec = load_blueprint(app_id)["spec"]
            with self.subTest(app=app_id):
                self.assertFalse(spec.get("dependency_map"), "the guild binds dependencies")
                for agent in spec["agents"]:
                    self.assertFalse(agent.get("dependency_map"), f"agent {agent.get('name')} binds dependencies")

    def test_annotations_use_a_known_selection(self):
        for app_id in app_ids():
            for field, prop in launch_fields(load_blueprint(app_id)):
                annotation = prop.get("x-rustic-profile")
                if annotation is None:
                    continue
                with self.subTest(app=app_id, field=field):
                    self.assertIn(annotation.get("selection"), ("single", "multiple"))
                    self.assertNotIn("value_shape", annotation)


class Routes(unittest.TestCase):
    def test_no_route_sends_a_message_back_to_the_agent_that_produced_it(self):
        # rustic-ai core never delivers a message to its own sender, so such a
        # message is silently dropped and the workflow stalls.
        topic_pattern = re.compile(r'\\?"topics\\?"\s*:\s*\\?"([\w.:-]+)')
        for app_id in app_ids():
            spec = load_blueprint(app_id)["spec"]
            agents = spec.get("agents") or []
            for index, route in enumerate((spec.get("routes") or {}).get("steps") or []):
                source = next((a for a in agents
                               if (route.get("agent") or {}).get("id") and a.get("id") == route["agent"]["id"]
                               or (route.get("agent") or {}).get("name") and a.get("name") == route["agent"]["name"]),
                              None)
                if source is None:
                    continue
                own = set(source.get("additional_topics") or [])
                handler = (route.get("transformer") or {}).get("handler") or ""
                targets = topic_pattern.findall(handler)
                destination = (route.get("destination") or {}).get("topics")
                targets += destination if isinstance(destination, list) else [destination] if destination else []
                for topic in targets:
                    with self.subTest(app=app_id, route=index):
                        self.assertNotIn(topic, own, f"route {index} from {source.get('id')} sends to its own topic {topic}")


def check_requirements(test, owner, requirements):
    if requirements is None:
        return
    test.assertLessEqual(set(requirements), {"secrets", "oauth"}, f"{owner} has an unknown requirements field")
    for index, secret in enumerate(requirements.get("secrets") or []):
        test.assertIsInstance(secret, dict, f"{owner}.secrets[{index}] is scalar")
        test.assertLessEqual(set(secret), {"key", "env", "label", "optional"}, f"{owner}.secrets[{index}]")
        test.assertRegex(secret["key"], r"\S")
        test.assertRegex(secret.get("env") or secret["key"], r"^[A-Za-z_][A-Za-z0-9_]*$")
        test.assertIsInstance(secret.get("label"), str)
        test.assertIsInstance(secret.get("optional"), bool)
    for index, oauth in enumerate(requirements.get("oauth") or []):
        test.assertIsInstance(oauth, dict, f"{owner}.oauth[{index}] is scalar")
        test.assertRegex(oauth["provider"], r"\S")
        test.assertRegex(oauth["env"], r"^[A-Za-z_][A-Za-z0-9_]*$")
        test.assertIsInstance(oauth.get("label"), str)
        test.assertIsInstance(oauth.get("optional"), bool)
        test.assertIsInstance(oauth.get("scopes"), list)


class RegistryEntries(unittest.TestCase):
    def test_entries_and_implementations_use_only_structured_credential_requirements(self):
        entries = list(host_entries().values())
        for app, app_entries in app_registries().items():
            entries += app_entries
        for entry in entries:
            with self.subTest(entry=entry["class_name"]):
                check_requirements(self, f"agent {entry['class_name']}", entry.get("requirements"))
                self.assertNotIn("secrets", entry)
                self.assertNotIn("oauth", entry)
        for impl_id, impl in implementations().items():
            with self.subTest(implementation=impl_id):
                check_requirements(self, impl_id, impl.get("requirements"))
                for preset in impl.get("presets") or []:
                    check_requirements(self, f"{impl_id} preset {preset.get('id')}", preset.get("requirements"))

    def test_provider_neutral_agents_ask_for_no_credentials(self):
        # The model's credentials come with its profile, not with the agent.
        neutral = {LLM_AGENT, REACT_AGENT, "rustic_ai.uniko_agent.agent.MemoryAgent"}
        for app, entries in app_registries().items():
            for entry in entries:
                if entry["class_name"] in neutral:
                    with self.subTest(app=app, entry=entry["class_name"]):
                        self.assertIsNone(entry.get("requirements"))

    def test_the_fact_checker_asks_for_its_google_key_as_an_optional_credential(self):
        for app, entries in app_registries().items():
            for entry in entries:
                if entry["class_name"] == "rustic_ai.fact_checker.agent.FactCheckerAgent":
                    self.assertEqual(entry["requirements"]["secrets"], [{
                        "key": "GOOGLE_CLOUD_API_KEY", "env": "GOOGLE_CLOUD_API_KEY",
                        "label": "Google Fact Check API Key", "optional": True,
                    }])

    def test_llm_agents_pin_the_runtime_that_preserves_typed_react_provider_failures(self):
        found = 0
        for app, entries in app_registries().items():
            for entry in entries:
                if entry["class_name"] not in (LLM_AGENT, REACT_AGENT):
                    continue
                found += 1
                with self.subTest(app=app, entry=entry["class_name"]):
                    version, _ = pinned(entry.get("package"), "rusticai-llm-agent")
                    self.assertIsNotNone(version, f"{entry['package']} is not an exact rusticai-llm-agent pin")
                    self.assertGreaterEqual(version_tuple(version), (1, 5, 2))
        self.assertGreater(found, 0)

    def test_web_search_agents_pin_the_runtime_that_takes_its_provider_as_a_dependency(self):
        found = 0
        for app, entries in app_registries().items():
            for entry in entries:
                if entry["class_name"] != WEB_SEARCH_AGENT:
                    continue
                found += 1
                with self.subTest(app=app):
                    version, extras = pinned(entry.get("package"), "rusticai-serpapi")
                    self.assertIsNotNone(version, f"{entry['package']} is not an exact rusticai-serpapi pin")
                    self.assertGreaterEqual(version_tuple(version), (1, 5, 2))
                    # The local browser search, the keyless default, is the [local] extra.
                    self.assertEqual(extras, "[local]")
        self.assertGreater(found, 0)


class DependencyChoices(unittest.TestCase):
    def test_multi_llm_defaults_every_initial_responder_to_the_default_chat_profile(self):
        spec = load_blueprint("ai.rustic.multi-llm")["spec"]
        configuration = spec["configuration"]
        schema = spec["configuration_schema"]["properties"]
        self.assertEqual(configuration["model_1"], "llm")
        self.assertEqual(configuration["model_2"], "llm")
        self.assertEqual(configuration["model_1_system_prompt"], schema["model_1_system_prompt"]["default"])
        self.assertEqual(configuration["model_2_system_prompt"], schema["model_2_system_prompt"]["default"])
        self.assertNotIn("analyser_model", configuration)
        self.assertIn("llm", configuration["dynamic_models"])

    def test_multi_llm_offers_only_the_default_profile_and_presets_from_here(self):
        # Studio preselects the listed models the organization has and skips
        # the rest, so the list names profile ids a host can have: `llm`, its
        # default model, and presets of the implementations published here.
        presets = {preset.get("id") for impl in implementations().values() for preset in impl.get("presets") or []}
        for key in load_blueprint("ai.rustic.multi-llm")["spec"]["configuration"]["dynamic_models"]:
            self.assertIn(key, presets | {"llm"})

    def test_uniko_research_waits_for_every_scrape_and_memory_ingest_before_synthesis(self):
        blueprint = load_blueprint("ai.rustic.uniko-research")
        spec = blueprint["spec"]
        agents = {agent["id"]: agent for agent in spec["agents"]}
        routes = spec["routes"]["steps"]
        formats = {route["message_format"] for route in routes}
        text = json.dumps(blueprint)

        self.assertNotIn("google_agent", agents)
        self.assertNotIn("basic_wiring_agent", agents)
        self.assertEqual(agents["research_completion_barrier"]["class_name"],
                         "rustic_ai.core.agents.eip.aggregating_agent.AggregatingAgent")
        self.assertTrue(all(agent.get("listen_to_default_topic") is False for agent in spec["agents"]))
        self.assertIn("rustic_ai.playwright.agent.WebScrapingCompleted", formats)
        self.assertIn("rustic_ai.uniko_agent.models.IngestOutcome", formats)
        self.assertIn("rustic_ai.core.agents.eip.aggregating_agent.AggregatedMessages", formats)
        self.assertEqual(spec["configuration"]["query_agent_llm"], "llm")
        self.assertEqual(spec["configuration"]["synthesis_agent_llm"], "llm")
        context_agent = agents["question_context_agent"]
        self.assertEqual(context_agent["class_name"], LLM_AGENT)
        self.assertEqual(context_agent["additional_topics"], ["question_context"])
        selector = spec["configuration_schema"]["properties"]["question_context_agent_llm"]
        self.assertEqual(selector["title"], "Context Model")
        self.assertEqual(selector["default"], "llm")
        self.assertEqual(selector["x-rustic-profile"]["target"],
                         {"kind": "agent_dependency", "agent_id": "question_context_agent", "dependency_key": "llm"})
        self.assertEqual(spec["configuration"]["question_context_agent_llm"], "llm")
        self.assertEqual(spec["configuration"]["max_research_attempts"], 3)
        self.assertEqual(spec["configuration_schema"]["properties"]["max_research_attempts"], {
            "type": "integer",
            "title": "Maximum web search attempts",
            "description": "How many different search strategies may be tried before returning an inconclusive result.",
            "default": 3,
            "minimum": 1,
            "maximum": 5,
        })
        initial_recall = next(r for r in routes if r["message_format"].endswith(".RecallResponse"))
        self.assertRegex(initial_recall["transformer"]["handler"], r"\$Synthesis\(\)")
        self.assertRegex(initial_recall["transformer"]["handler"], r"score > 0\.05")
        self.assertRegex(initial_recall["transformer"]["handler"], r"\$\.context\.original_query")
        synthesis = [r for r in routes if (r.get("agent") or {}).get("name") == "Synthesis Agent"]
        self.assertGreaterEqual(len(synthesis), 3)
        self.assertTrue(any("insufficient_evidence" in ((r.get("transformer") or {}).get("handler") or "")
                            for r in synthesis))
        self.assertTrue(any(":research:" in ((r.get("transformer") or {}).get("handler") or "") for r in routes))
        self.assertNotIn("guild_state.answered", text)
        for removed in ("memory_answer", "memory_observe", "ObserveTurnRequest", "ObserveResult", "AnswerResponse"):
            self.assertNotIn(removed, text, removed)

    def test_uniko_research_launches_with_keyless_memory(self):
        spec = load_blueprint("ai.rustic.uniko-research")["spec"]
        default = spec["configuration_schema"]["properties"]["memory_agent_uniko"]["default"]
        self.assertEqual(spec["configuration"]["memory_agent_uniko"], default)
        preset = next(p for p in implementations()["ai.rustic.uniko-memory"]["presets"] if p["id"] == default)
        self.assertIsNone(preset.get("requirements"))
        self.assertEqual(load_package_file("ai.rustic.uniko-research", "manifest.json")
                         ["preferred_implementation"]["uniko"], "ai.rustic.uniko-memory")

    def test_research_apps_choose_their_search_provider_at_launch_without_a_key_by_default(self):
        impls = implementations()
        keyless = next(p for p in impls["ai.rustic.browser-search"]["presets"] if p["id"] == "search")
        self.assertIsNone(keyless.get("requirements"))
        serpapi = next(p for p in impls["ai.rustic.serpapi-search"]["presets"] if p["id"] == "search_serpapi")
        self.assertEqual(serpapi["requirements"]["secrets"][0]["key"], "SERP_API_KEY")
        for app_id in ("ai.rustic.researcher", "ai.rustic.uniko-research"):
            with self.subTest(app=app_id):
                spec = load_blueprint(app_id)["spec"]
                agent = next(a for a in spec["agents"] if a.get("id") == "serp_agent")
                self.assertEqual(agent["class_name"], WEB_SEARCH_AGENT)
                field = spec["configuration_schema"]["properties"]["serp_agent_search"]
                self.assertEqual(field["default"], "search")
                self.assertEqual(field["x-rustic-profile"]["target"],
                                 {"kind": "agent_dependency", "agent_id": "serp_agent", "dependency_key": "search"})

    def test_researcher_asks_for_a_synchronous_filesystem_and_compact_chunks(self):
        # VectorAgent opens documents with the synchronous fsspec API, which
        # fails on an asynchronous filesystem; BGE Small embeds at most 512
        # tokens at a time. Both needs are shared, so the app states the
        # capabilities instead of binding a profile at launch.
        manifest = load_package_file("ai.rustic.researcher", "manifest.json")
        stated = stated_needs(manifest)["Vector Agent"]
        self.assertIn("synchronous", stated["filesystem"][1])
        self.assertIn("compact-chunks", stated["textsplitter"][1])
        properties = load_blueprint("ai.rustic.researcher")["spec"]["configuration_schema"]["properties"]
        self.assertEqual(set(properties), {"serp_agent_search"})

    def test_preferred_implementations_exist_and_offer_the_capabilities_asked_for(self):
        impls = implementations()
        for app_id in app_ids():
            manifest = load_package_file(app_id, "manifest.json")
            preferred = manifest.get("preferred_implementation") or {}
            for key, impl_id in preferred.items():
                with self.subTest(app=app_id, key=key):
                    self.assertIn(impl_id, impls, f"preferred_implementation.{key} names {impl_id}, not in implementations/")
            for owner, needs in stated_needs(manifest).items():
                for key, (need_type, capabilities) in needs.items():
                    if not capabilities or key not in preferred:
                        continue
                    with self.subTest(app=app_id, owner=owner, key=key):
                        impl = impls[preferred[key]]
                        self.assertEqual(impl["provided_type"], need_type)
                        offered = [set(impl.get("capabilities") or []) | set(p.get("capabilities") or [])
                                   for p in impl.get("presets") or []]
                        self.assertTrue(any(set(capabilities) <= caps for caps in offered),
                                        f"no preset of {impl['id']} has {capabilities}")


if __name__ == "__main__":
    unittest.main()
