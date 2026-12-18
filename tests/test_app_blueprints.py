"""Checks every app's packed blueprint, registry entries and dependency choices.

They were Rustic Studio's checks of its bundled blueprints
(scripts/blueprint-launch-fields.test.cjs and the blueprint and pin checks of
scripts/credential-catalog.test.cjs) and now run against the apps here:

- launch fields: an LLM chosen at launch isn't overridden, titles are
  readable, every plain value is used, and a field binds only a need its
  agent uses at agent scope (a shared need is bound once, in Studio);
- routes: none sends a message back to its own sender, none marks a message
  for the chat as forwarded, and a user message a route re-delivers is
  handled once;
- registry entries: structured credential requirements, and the LLMAgent and
  WebSearchAgent pins;
- dependency choices: launch fields that name no profile, model launch
  fields that are optional, the defaults Multi-LLM and Uniko Research launch
  with, keyless search and memory as the system defaults, one default preset
  per implementation, and preferred implementations that exist here and can
  satisfy the capabilities an app asks for.

They read build/blueprints and build/packages (make pack blueprints), and
the YAML files here (host/, implementations/, apps/*/registry.yaml).
"""

import json
from pathlib import Path
import re
import unittest

from blueprints import ROOT, app_ids, load_blueprint, load_package_file, load_yaml

LLM_TYPE = "rustic_ai.core.guild.agent_ext.depends.llm.llm.LLM"
# Model launch fields an app requires on purpose, with the reason at the check.
REQUIRED_MODEL_FIELDS = {("ai.rustic.multi-llm", "model_1"), ("ai.rustic.multi-llm", "model_2")}
LLM_AGENT = "rustic_ai.llm_agent.llm_agent.LLMAgent"
REACT_AGENT = "rustic_ai.llm_agent.react.react_agent.ReActAgent"
WEB_SEARCH_AGENT = "rustic_ai.serpapi.search.WebSearchAgent"
SEARCH_PROVIDER = "rustic_ai.serpapi.search.SearchProvider"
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
    """The newest version of each implementation, by id. implementations/ keeps
    every released version, one file each; Forge offers the newest, and chooses
    an older one for a launch only when the newest doesn't fit the agent's lock."""
    newest = {}
    for impl in (load_yaml(p) for p in sorted((ROOT / "implementations").glob("*.yaml"))):
        current = newest.get(impl["id"])
        if current is None or version_tuple(str(impl["version"])) > version_tuple(str(current["version"])):
            newest[impl["id"]] = impl
    return newest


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
                # A field may bind the same need of several agents (agent_ids).
                for agent_id in target.get("agent_ids") or [target.get("agent_id")]:
                    with self.subTest(app=app_id, field=field, agent=agent_id):
                        agent = agents.get(agent_id)
                        self.assertIsNotNone(agent, f"{field} targets missing agent {agent_id}")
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
                    # A message for the chat is for the user proxies; an agent that also hears the chat (a
                    # scope agent, to record answers) is not meant to get it back.
                    if topic == "user_message_broadcast":
                        continue
                    with self.subTest(app=app_id, route=index):
                        self.assertNotIn(topic, own, f"route {index} from {source.get('id')} sends to its own topic {topic}")

    def test_a_message_for_the_chat_is_not_marked_forwarded(self):
        # The chat shows a forwarded message under the sender of the message
        # the step handled (its on_behalf_of): for an agent's own reply, the user.
        for app_id in app_ids():
            for index, route in enumerate((load_blueprint(app_id)["spec"].get("routes") or {}).get("steps") or []):
                if (route.get("destination") or {}).get("topics") == "user_message_broadcast":
                    with self.subTest(app=app_id, route=index):
                        self.assertFalse(route.get("mark_forwarded"), f"route {index} marks its message forwarded")

    def test_a_routed_user_message_is_handled_once(self):
        # The user proxy sends every user message to the default topic, and a
        # guild route for that message sends a second copy where it says. An
        # agent that gets the routed copy and also hears the default topic
        # handles the message twice (Scout and Data Desk answered every question
        # twice) unless a predicate makes it act only on the topic the copy was
        # routed to. Routes whose topics are chosen at run time (a JSONata
        # variable) are not checked.
        topic_pattern = re.compile(r'\\?"topics\\?"\s*:\s*\\?"([\w.:-]+)')
        user_proxy = "rustic_ai.core.agents.utils.user_proxy_agent.UserProxyAgent"
        for app_id in app_ids():
            spec = load_blueprint(app_id)["spec"]
            agents = spec.get("agents") or []
            for index, route in enumerate((spec.get("routes") or {}).get("steps") or []):
                if route.get("agent_type") != user_proxy or route.get("method_name") != "unwrap_and_forward_message":
                    continue
                destination = (route.get("destination") or {}).get("topics")
                targets = set(destination if isinstance(destination, list) else [destination] if destination else [])
                targets |= set(topic_pattern.findall((route.get("transformer") or {}).get("handler") or ""))
                with self.subTest(app=app_id, route=index):
                    # Both copies would arrive on one topic, where no predicate can tell them apart.
                    self.assertNotIn(
                        "default_topic",
                        targets,
                        f"route {index} sends the user's message to the default topic, where the user proxy already "
                        "sends it: route it to a topic of its own",
                    )
                for agent in agents:
                    if not (targets & set(agent.get("additional_topics") or [])):
                        continue
                    if not agent.get("listen_to_default_topic", True):
                        continue
                    guarded = any(
                        "topic_published_to" in str((predicate or {}).get("expression") or "")
                        for predicate in (agent.get("predicates") or {}).values()
                    )
                    with self.subTest(app=app_id, route=index, agent=agent.get("id")):
                        self.assertTrue(
                            guarded,
                            f"{agent.get('id')} gets route {index}'s copy of the user's "
                            f"{str(route.get('message_format')).rsplit('.', 1)[-1]} and the user proxy's copy on the "
                            "default topic: route it to a topic of its own and give the agent's handler a predicate "
                            "on message.topic_published_to",
                        )

    def test_agents_behind_a_scope_agent_do_not_hear_the_default_topic(self):
        # The user proxy sends every user message to the default topic too. An
        # agent behind a scope agent's route that heard it would act on the
        # message before the scope agent decided, and act on a replied one.
        scope_agent = "rustic_ai.router.agent.ScopeAgent"
        for app_id in app_ids():
            agents = load_blueprint(app_id)["spec"].get("agents") or []
            for sorter in (a for a in agents if a.get("class_name") == scope_agent):
                with self.subTest(app=app_id, agent=sorter.get("id")):
                    self.assertFalse(sorter.get("listen_to_default_topic", True))
                topics = {r["topic"] for r in sorter["properties"]["routes"] if r.get("topic")}
                for agent in agents:
                    if agent is sorter or not topics & set(agent.get("additional_topics") or []):
                        continue
                    with self.subTest(app=app_id, agent=agent.get("id")):
                        self.assertFalse(
                            agent.get("listen_to_default_topic", True),
                            f"{agent.get('id')} is behind {sorter.get('id')} and also hears the default topic",
                        )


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

    def test_vertex_agents_take_their_project_from_a_dependency_not_the_launch(self):
        vertex = {"rustic_ai.vertexai.agents.image_generation.VertexAiImagenAgent",
                  "rustic_ai.vertexai.agents.content_moderation.ContentModerationAgent"}
        found = 0
        for app, entries in app_registries().items():
            for entry in entries:
                if entry["class_name"] not in vertex:
                    continue
                found += 1
                with self.subTest(app=app, entry=entry["class_name"]):
                    # The key belongs to the Vertex AI project profile, so the
                    # agent asks for none of its own.
                    self.assertNotIn("requirements", entry)
                    self.assertEqual(entry["package"], "rusticai-vertexai==1.6.0")
        self.assertEqual(found, 2)
        for app_id in app_ids():
            spec = load_blueprint(app_id)["spec"]
            for agent in spec["agents"]:
                if agent["class_name"] not in vertex:
                    continue
                with self.subTest(app=app_id, agent=agent["name"]):
                    self.assertNotIn("project_id", agent["properties"])
                    self.assertNotIn("location", agent["properties"])
                    # An entry would bind the need, and preflight would never ask for it.
                    self.assertNotIn("vertex_project", agent.get("dependency_map") or {})
                    self.assertFalse(
                        [field for field in spec["configuration_schema"]["properties"] if field.startswith("vertex_")]
                    )

    def test_the_vertex_project_implementation_holds_the_key_content(self):
        impl = load_yaml(ROOT / "implementations" / "ai.rustic.vertex-project-1.0.0.yaml")
        self.assertEqual(impl["provided_type"], "rustic_ai.vertexai.agent_ext.project.VertexAIProject")
        self.assertEqual(impl["package"], "rusticai-vertexai==1.6.0")
        self.assertEqual([slot["env"] for slot in impl["credential_slots"]], ["GOOGLE_CLOUD_SERVICE_ACCOUNT_KEY"])
        self.assertEqual(impl["properties_schema"]["required"], ["project_id"])

    def test_the_notion_agent_takes_its_token_from_a_credential_requirement(self):
        spec = load_blueprint("ai.rustic.personal-workspace")["spec"]
        notion = next(a for a in spec["agents"] if a["id"] == "notion_mcp_agent")
        self.assertNotIn("NOTION_TOKEN", json.dumps(notion))
        entry = next(e for e in app_registries()["personal-workspace"] if e["class_name"] == notion["class_name"])
        self.assertEqual(entry["requirements"]["secrets"], [{
            "key": "NOTION_TOKEN", "env": "NOTION_TOKEN", "label": "Notion integration token", "optional": False,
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

    def test_web_search_agents_and_search_implementations_pin_one_serpapi(self):
        # Forge installs a bound implementation's package into the agent's locked environment on top of the
        # agent's own pins (dependencies/bindings.go). Two exact pins of rusticai-serpapi don't fit, and the launch
        # fails with ErrResolversDontFit (lockedenv/lockedenv.go). Forge 0.11.0 and later choose the stored version
        # that fits; so the newest version of every search implementation a WebSearchAgent can be bound to pins
        # the version every app's WebSearchAgent pins, and they are released together.
        providers = {
            impl_id: pinned(re.sub(r"\[[^\]]*\]", "", impl["package"]), "rusticai-serpapi")[0]
            for impl_id, impl in implementations().items()
            if impl.get("provided_type") == SEARCH_PROVIDER
        }
        self.assertGreater(len(providers), 0)
        agents = {
            app: pinned(entry["package"], "rusticai-serpapi")[0]
            for app, entries in app_registries().items()
            for entry in entries
            if entry["class_name"] == WEB_SEARCH_AGENT
        }
        self.assertGreater(len(agents), 0)
        for impl_id, version in providers.items():
            for app, agent_version in agents.items():
                with self.subTest(implementation=impl_id, app=app):
                    self.assertIsNotNone(version, f"{impl_id} is not an exact rusticai-serpapi pin")
                    self.assertEqual(version, agent_version)


class DependencyChoices(unittest.TestCase):
    def test_model_launch_fields_are_optional_and_name_no_profile(self):
        # A launch field is a per-launch choice. Left empty, the need falls
        # through to the app's binding or the organization's default (or the
        # preflight asks for one). A required field, or a default profile id
        # such as `llm` that only some hosts have, binds the need at launch
        # level: the bindings never reach the agent, and Forge refuses the
        # launch when no profile has that id.
        found = 0
        for app_id in app_ids():
            spec = load_blueprint(app_id)["spec"]
            schema = spec.get("configuration_schema") or {}
            required = set(schema.get("required") or [])
            configuration = spec.get("configuration") or {}
            for field, prop in launch_fields({"spec": spec}):
                if (prop.get("x-rustic-profile") or {}).get("required_type") != LLM_TYPE:
                    continue
                found += 1
                with self.subTest(app=app_id, field=field):
                    # Model Explorer's two pickers are the comparison itself:
                    # left empty, both agents would share one default model.
                    if (app_id, field) not in REQUIRED_MODEL_FIELDS:
                        self.assertNotIn(field, required)
                    self.assertNotIn("default", prop)
                    self.assertNotIn(field, configuration)
        self.assertGreater(found, 0)

    def test_launch_fields_name_no_profile(self):
        # A field left unchanged follows the app's and organization's
        # defaults, then the system default. A default naming a profile id
        # binds the need at launch instead, and Forge refuses it. Forge lets a
        # launch leave out a field that binds an agent's need even when the
        # schema requires it, but Studio's form marks a required field and
        # won't submit it empty: only a field the app means to be chosen at
        # every launch may be required.
        for app_id in app_ids():
            spec = load_blueprint(app_id)["spec"]
            schema = spec.get("configuration_schema") or {}
            required = set(schema.get("required") or [])
            configuration = spec.get("configuration") or {}
            for field, prop in launch_fields({"spec": spec}):
                if "x-rustic-profile" not in prop:
                    continue
                with self.subTest(app=app_id, field=field):
                    self.assertNotIn("default", prop)
                    self.assertNotIn(field, configuration)
                    # Model Explorer's two pickers are the exception (see
                    # REQUIRED_MODEL_FIELDS): the comparison needs both.
                    kind = (profile_target(prop) or {}).get("kind")
                    if kind == "agent_dependency" and (app_id, field) not in REQUIRED_MODEL_FIELDS:
                        self.assertNotIn(field, required)

    def test_implementations_mark_one_default_preset_and_require_the_forge_that_reads_it(self):
        for path in sorted((ROOT / "implementations").glob("*.yaml")):
            impl = load_yaml(path)
            marked = [p["id"] for p in impl.get("presets") or [] if p.get("default")]
            with self.subTest(implementation=path.name):
                self.assertLessEqual(len(marked), 1, f"more than one default preset: {marked}")
                if marked or impl.get("per_key"):
                    floor = str((impl.get("engines") or {}).get("forge", "")).lstrip(">=^~ ")
                    self.assertGreaterEqual(version_tuple(floor), (0, 11, 0))

    def test_apps_with_a_model_prefer_the_litellm_implementation(self):
        for app_id in app_ids():
            spec = load_blueprint(app_id)["spec"]
            if not any((prop.get("x-rustic-profile") or {}).get("required_type") == LLM_TYPE
                       for _, prop in launch_fields({"spec": spec})):
                continue
            with self.subTest(app=app_id):
                preferred = load_package_file(app_id, "manifest.json").get("preferred_implementation") or {}
                self.assertEqual(preferred.get("llm"), "ai.rustic.litellm-chat")

    def test_apps_suggest_no_implementation_for_the_router_model(self):
        # router_llm follows the defaults like any model; the apps' release
        # notes say they no longer suggest an implementation for it.
        for app_id in app_ids():
            with self.subTest(app=app_id):
                preferred = load_package_file(app_id, "manifest.json").get("preferred_implementation") or {}
                self.assertNotIn("router_llm", preferred)

    def test_multi_llm_launches_with_its_responders_from_the_bindings(self):
        spec = load_blueprint("ai.rustic.multi-llm")["spec"]
        configuration = spec["configuration"]
        schema = spec["configuration_schema"]["properties"]
        self.assertEqual(configuration["model_1_system_prompt"], schema["model_1_system_prompt"]["default"])
        self.assertEqual(configuration["model_2_system_prompt"], schema["model_2_system_prompt"]["default"])
        self.assertNotIn("analyser_model", configuration)
        # The models /add-agent offers are chosen at launch; none are preset.
        self.assertNotIn("dynamic_models", configuration)
        self.assertEqual(schema["dynamic_models"]["x-rustic-profile"]["target"]["kind"], "runtime_catalog")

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
        self.assertNotIn("query_agent_llm", spec["configuration"])
        self.assertNotIn("synthesis_agent_llm", spec["configuration"])
        context_agent = agents["question_context_agent"]
        self.assertEqual(context_agent["class_name"], LLM_AGENT)
        self.assertEqual(context_agent["additional_topics"], ["question_context"])
        selector = spec["configuration_schema"]["properties"]["question_context_agent_llm"]
        self.assertEqual(selector["title"], "Model")
        self.assertNotIn("default", selector)
        self.assertEqual(selector["x-rustic-profile"]["target"],
                         {"kind": "agent_dependency", "agent_id": "question_context_agent", "dependency_key": "llm"})
        self.assertNotIn("question_context_agent_llm", spec["configuration"])
        self.assertEqual(spec["configuration"]["max_research_attempts"], 3)
        self.assertEqual(spec["configuration_schema"]["properties"]["max_research_attempts"], {
            "type": "integer",
            "title": "Search attempts",
            "description": "How many search strategies to try before answering with what was found. 1 to 5.",
            "default": 3,
            "minimum": 1,
            "maximum": 5,
            "x-rustic-field": {"section": "research"},
        })
        initial_recall = next(r for r in routes if r["message_format"].endswith(".RecallResponse"))
        self.assertRegex(initial_recall["transformer"]["handler"], r"\$Synthesis\(\)")
        self.assertRegex(initial_recall["transformer"]["handler"], r"score > 0\.05")
        self.assertRegex(initial_recall["transformer"]["handler"], r"\$\.context\.original_query")
        synthesis = [r for r in routes if (r.get("agent") or {}).get("name") == "Research Analyst"]
        self.assertGreaterEqual(len(synthesis), 3)
        self.assertTrue(any("insufficient_evidence" in ((r.get("transformer") or {}).get("handler") or "")
                            for r in synthesis))
        self.assertTrue(any(":research:" in ((r.get("transformer") or {}).get("handler") or "") for r in routes))
        self.assertNotIn("guild_state.answered", text)
        for removed in ("memory_answer", "memory_observe", "ObserveTurnRequest", "ObserveResult", "AnswerResponse"):
            self.assertNotIn(removed, text, removed)

    def test_uniko_research_memory_follows_the_defaults_which_are_keyless(self):
        # The field names no profile: the need takes the organization's
        # default, else the system default, the preset uniko-memory marks.
        spec = load_blueprint("ai.rustic.uniko-research")["spec"]
        self.assertNotIn("default", spec["configuration_schema"]["properties"]["memory_agent_uniko"])
        self.assertNotIn("memory_agent_uniko", spec["configuration"])
        marked = [p for p in implementations()["ai.rustic.uniko-memory"]["presets"] if p.get("default")]
        self.assertEqual([p["id"] for p in marked], ["uniko_local"])
        self.assertIsNone(marked[0].get("requirements"))
        self.assertEqual(load_package_file("ai.rustic.uniko-research", "manifest.json")
                         ["preferred_implementation"]["uniko"], "ai.rustic.uniko-memory")

    def test_research_apps_choose_their_search_provider_at_launch_without_a_key_by_default(self):
        # The field names no profile: the need takes the organization's
        # default, else the system default, the keyless preset browser
        # search marks.
        impls = implementations()
        marked = [p for p in impls["ai.rustic.browser-search"]["presets"] if p.get("default")]
        self.assertEqual([p["id"] for p in marked], ["search"])
        self.assertIsNone(marked[0].get("requirements"))
        self.assertFalse(any(p.get("default") for p in impls["ai.rustic.serpapi-search"]["presets"]))
        serpapi = next(p for p in impls["ai.rustic.serpapi-search"]["presets"] if p["id"] == "search_serpapi")
        self.assertEqual(serpapi["requirements"]["secrets"][0]["key"], "SERP_API_KEY")
        for app_id in ("ai.rustic.researcher", "ai.rustic.uniko-research"):
            with self.subTest(app=app_id):
                spec = load_blueprint(app_id)["spec"]
                agent = next(a for a in spec["agents"] if a.get("id") == "serp_agent")
                self.assertEqual(agent["class_name"], WEB_SEARCH_AGENT)
                field = spec["configuration_schema"]["properties"]["serp_agent_search"]
                self.assertNotIn("default", field)
                self.assertNotIn("serp_agent_search", spec.get("configuration") or {})
                self.assertEqual(field["x-rustic-profile"]["target"],
                                 {"kind": "agent_dependency", "agent_id": "serp_agent", "dependency_key": "search"})

    def test_researcher_asks_for_a_synchronous_filesystem_and_any_splitter(self):
        # VectorAgent opens documents with the synchronous fsspec API, which
        # fails on an asynchronous filesystem, so the app states the
        # capability. It asks nothing of the splitter: the splitter fits its
        # chunks to the embeddings bound beside it (BGE Small embeds at most
        # 512 tokens at a time).
        manifest = load_package_file("ai.rustic.researcher", "manifest.json")
        stated = stated_needs(manifest)["Knowledge Base"]
        self.assertIn("synchronous", stated["filesystem"][1])
        self.assertNotIn("textsplitter", stated)
        properties = load_blueprint("ai.rustic.researcher")["spec"]["configuration_schema"]["properties"]
        self.assertEqual(set(properties), {"research_manager_llm", "serp_agent_search"})

    def test_text_splitter_fits_chunks_to_the_embeddings_bound_beside_it(self):
        impls = implementations()
        splitter = impls["ai.rustic.recursive-text-splitter"]
        # Optional: Forge never binds it for the splitter, which reads the
        # embeddings a vector store binds under the key its property names.
        self.assertEqual(splitter["needs"], [{
            "key_from_property": "embeddings_key",
            "type": "rustic_ai.core.guild.agent_ext.depends.embeddings.embeddings.Embeddings",
            "optional": True,
        }])
        key = splitter["properties_schema"]["properties"]["embeddings_key"]
        self.assertEqual(key["default"], "embeddings")
        embeddings = impls["ai.rustic.openai-embeddings"]
        limit = embeddings["properties_schema"]["properties"]["max_input_tokens"]
        self.assertTrue(limit["x-rustic-not-credential"])
        # The splitter reads the limit from the release that fits chunks to it.
        self.assertEqual(splitter["package"], embeddings["package"])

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
