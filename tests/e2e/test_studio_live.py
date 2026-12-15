"""End-to-end test of the "Live" case in Rustic Studio's design for agents in
packages and dependencies in Studio (rustic-studio
docs/rfc/agents-in-packages-dependencies-in-studio.md, Testing): a fresh
Studio, with no seed but its platform catalog, installs Todo from a store,
binds its dependencies and runs it; Multi-LLM's /add-agent adds a model from
another implementation, and it runs locked.

It drives a real `forge server`, configured as Studio configures it (rustic-ui
src/electron-main.ts and src/electron-dependencies.ts), over its HTTP API and
the chat sockets Studio opens. The apps are packed from apps/, signed with a
throwaway Ed25519 key, published in a store served from 127.0.0.1, and
installed from it. The language model is a fake OpenAI-compatible server on
127.0.0.1 (fake_llm.py), reached through test implementations
(fixtures/implementations); no API key or credential is used.

Run it with `make e2e` (run.sh), which builds Forge and sets the E2E_*
variables read here. The steps run in order and share one server.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from fake_llm import FakeLLMServer
from harness import ORG_ID, USER_ID, Forge, StaticSite

REPO = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
LLM = "rustic_ai.core.guild.agent_ext.depends.llm.llm.LLM"
FS = "fsspec.implementations.dirfs.DirFileSystem"
TODO = "ai.rustic.todo"
MULTI_LLM = "ai.rustic.multi-llm"
TEST_IMPL = "test.rustic-e2e.echo-llm"
TEST_IMPL_ALT = "test.rustic-e2e.echo-llm-alt"
APPS = ["apps/todo", "apps/multi-llm"]
# The implementations the store publishes for the apps' needs.
DEP_IDS = ["ai.rustic.litellm-chat", "ai.rustic.filesystem-local", "ai.rustic.kvstore-memory", "ai.rustic.llm-router"]
ROUTER = "rustic_ai.router.models.Router"


def newest_implementation(impl_id: str) -> str:
    """implementations/ keeps every released version as <id>-<version>.yaml;
    the newest one's file, relative to the repository."""
    def key(path: Path):
        version = path.name[len(impl_id) + 1 : -len(".yaml")]
        return tuple(int(part) for part in version.split(".") if part.isdigit())

    files = [
        path
        for path in (REPO / "implementations").glob(f"{impl_id}-*.yaml")
        if path.name[len(impl_id) + 1 : len(impl_id) + 2].isdigit()
    ]
    assert files, f"no version of {impl_id} in implementations/"
    return str(max(files, key=key).relative_to(REPO))


DEPS = [newest_implementation(impl_id) for impl_id in DEP_IDS]
# The organization defaults Studio offers from its built-in presets
# (PRESET_DEFAULTS in rustic-ui src/electron-dependencies.ts). With no local
# model there is none for llm.
PRESET_DEFAULTS = {
    "code_runner": "code_runner",
    "data_analyzer": "data_analyzer",
    "embeddings": "embeddings_openai",
    "filesystem": "filesystem_sync",
    "kvstore": "kvstore",
    "search": "search",
    "textsplitter": "textsplitter",
    "uniko": "uniko_local",
    "upload_reader": "upload_reader",
    "vectorstore": "vectorstore",
}
# The fake model's names: one per profile, so a reply says which was bound.
MODEL_A, MODEL_B, MODEL_ALT = "e2e-model-a", "e2e-model-b", "e2e-model-alt"


def required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        pytest.skip(f"{name} is not set: run this test with `make e2e`")
    return value


def run(*args: str, cwd: Path | None = None) -> str:
    result = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        raise AssertionError(f"{' '.join(args)} failed ({result.returncode}):\n{result.stdout}\n{result.stderr}")
    return result.stdout


class World:
    """Everything the steps share: the server, the store, the fake model and
    what earlier steps created."""

    forge: Forge
    fake: FakeLLMServer
    site: StaticSite
    tmp: Path
    store_id: str = ""
    blueprints: dict[str, str]
    first_todo_guild: str = ""
    multi_llm_guild: str = ""

    def __init__(self) -> None:
        self.blueprints = {}

    def profile(self, profile_id: str, implementation: str, model: str, name: str) -> dict:
        return self.forge.put(
            f"/catalog/dependency-profiles/{profile_id}",
            {
                "implementation_id": implementation,
                "display_name": name,
                "capabilities": ["chat", "tools"],
                "properties": {"model": f"hosted_vllm/{model}", "conf": {"base_url": self.fake.base_url}},
            },
            params=self.forge.org(),
        )

    def bind(self, key: str, provided_type: str, profile_id: str, app_id: str | None = None) -> dict:
        body = {"level": "app" if app_id else "org", "key": key, "provided_type": provided_type, "profile_id": profile_id}
        if app_id:
            body["app_id"] = app_id
        return self.forge.put("/catalog/dependency-bindings", body, params=self.forge.org())

    def unbind(self, key: str, provided_type: str) -> None:
        self.forge.request(
            "DELETE",
            "/catalog/dependency-bindings",
            params=self.forge.org({"level": "org", "key": key, "provided_type": provided_type}),
        )

    def install(self, app_id: str) -> dict:
        version = self.store_version(app_id)
        body = {"user_id": USER_ID, "organization_id": ORG_ID, "approve_access": True}
        result = self.forge.post(
            f"/catalog/app-stores/{self.store_id}/apps/{app_id}/{version}/install", body, params=self.forge.org()
        )
        self.blueprints[app_id] = result["blueprint_id"]
        return result

    def store_version(self, app_id: str) -> str:
        apps = self.forge.get("/catalog/app-stores/apps", params=self.forge.org())
        return next(app["newest"] for app in apps if app["app_id"] == app_id)

    def guild(self, guild_id: str) -> dict:
        return self.forge.get(f"/api/guilds/{guild_id}")

    def environments(self) -> list[dict]:
        """The agent environments Forge built (FORGE_HOME/envs), as each
        environment.json describes it."""
        found = []
        for path in sorted((self.forge.home / "envs").glob("*/environment.json")):
            found.append(json.loads(path.read_text()))
        return found

    def environment_for(self, agent: dict) -> dict:
        """The environment an agent's lock and resolver packages select."""
        lock = agent["forge_lock"]
        resolvers = sorted(lock.get("resolvers") or [])
        matches = [
            env
            for env in self.environments()
            if env.get("lock_sha256") == lock["sha256"] and sorted(env.get("resolvers") or []) == resolvers
        ]
        assert len(matches) == 1, f"expected one environment for {agent['name']} ({lock}); found {matches}"
        return matches[0]


def studio_setup(forge: Forge, studio_resources: Path) -> None:
    """What Studio does once Forge is up: load its platform catalog (the only
    seed it keeps), then offer a profile from every built-in preset and the
    organization defaults it sets without asking."""
    seed = json.loads((studio_resources / "rustic-seed" / "agents.json").read_text())
    existing = forge.get("/catalog/agents") or {}
    for key, agent in seed.items():
        if key.startswith("rustic_ai.testing") or agent.get("qualified_class_name", key) in existing:
            continue
        forge.post("/catalog/agents", agent)

    provided: dict[str, str] = {}
    for implementation in forge.get("/catalog/dependency-implementations", params=forge.org()):
        if implementation["source"] != "builtin":
            continue
        for preset in implementation.get("presets") or []:
            profile_id = preset.get("id") or implementation["id"]
            forge.put(
                f"/catalog/dependency-profiles/{profile_id}",
                {
                    "implementation_id": implementation["id"],
                    "implementation_version": implementation["version"],
                    "preset": profile_id,
                },
                params=forge.org(),
            )
            provided[profile_id] = implementation["provided_type"]
    for key, profile_id in PRESET_DEFAULTS.items():
        if profile_id in provided:
            forge.put(
                "/catalog/dependency-bindings",
                {"key": key, "level": "org", "profile_id": profile_id, "provided_type": provided[profile_id]},
                params=forge.org(),
            )


@pytest.fixture(scope="module")
def world():
    forge_bin = Path(required_env("E2E_FORGE"))
    studio = Path(required_env("E2E_STUDIO_RESOURCES"))
    tmp = Path(required_env("E2E_TMP"))
    forge_python = os.environ.get("E2E_FORGE_PYTHON") or None
    studio_conf = studio / "rustic-forge-conf"
    registry = studio_conf / "forge-agent-registry.yaml"

    w = World()
    w.tmp = tmp
    started: list = []
    try:
        # 1. Pack Todo and Multi-LLM and the implementations their needs use,
        # with this repository's Makefile, into a work folder (not dist/).
        work = tmp / "work"
        work.mkdir()
        for name in ("apps", "implementations", "host", "tools"):
            (work / name).symlink_to(REPO / name)
        make = ["make", "-s", "-C", str(work), "-f", str(REPO / "Makefile"), f"FORGE={forge_bin}"]
        run(*make, "pack", f"APPS={' '.join(APPS)}", f"REGISTRY={registry}")
        run(*make, "pack-deps", f"DEPS={' '.join(DEPS)}")

        # Sign them with a throwaway key, offline, and trust it.
        run(str(forge_bin), "app", "keygen", "-o", str(tmp / "e2e-signing"))
        public_key = (tmp / "e2e-signing.pub").read_text().strip()
        publishers = {
            "publishers": [
                {"name": "Rustic AI (e2e test key)", "app_ids": ["ai.rustic."], "ed25519": [public_key]}
            ]
        }
        trust = tmp / "trusted-publishers.yaml"
        trust.write_text(yaml.safe_dump(publishers))
        run(*make, "sign", f"KEY={tmp / 'e2e-signing.key'}")
        run(*make, "verify", f"TRUST={trust}")

        # A store of them, served from 127.0.0.1 on a port the server binds
        # now (port 0), so nothing can take it before the store is served.
        site = StaticSite(tmp / "site")
        started.append(site)
        store_src = tmp / "store"
        store_src.mkdir()
        (store_src / "store.yaml").write_text(
            yaml.safe_dump(
                {
                    "schema": 1,
                    "name": "E2E Test Store",
                    "description": "Apps packed and signed by the end-to-end test.",
                    "url": site.url,
                    # Paths are relative to store.yaml.
                    "packages": [{"path": "../work/dist/*.rustic"}],
                    "dependencies": ["../work/dist/*.rdep"],
                }
            )
        )
        run(
            str(forge_bin), "store", "export",
            "--config", str(store_src / "store.yaml"),
            "--out", str(tmp / "site"),
            "--format", "json",
            "--trust", str(trust),
            "--require", "verified",
            "--registry", str(registry),
        )
        w.site = site.start()
        w.fake = FakeLLMServer().start()
        started.append(w.fake)

        # Studio's built-in implementations, and the test ones beside them.
        implementations = tmp / "implementations"
        shutil.copytree(studio_conf / "implementations", implementations)
        for fixture in (HERE / "fixtures" / "implementations").glob("*.yaml"):
            shutil.copy(fixture, implementations)

        home = tmp / "forge-home"
        home.mkdir()
        # Where a person adds publishers of their own; Studio's file comes in
        # through FORGE_TRUSTED_PUBLISHERS.
        shutil.copy(trust, home / "trusted-publishers.yaml")
        w.forge = Forge(
            forge_bin,
            home,
            studio_conf,
            implementations,
            Path(forge_python) if forge_python else None,
            log_path=Path(os.environ.get("E2E_LOG", tmp / "forge.log")),
            # Signed packages are checked offline against the trusted key, and
            # locked environments are never re-resolved.
            trust_mode="trusted",
        )
        if os.environ.get("E2E_UV_CACHE"):
            w.forge.env["FORGE_UV_CACHE_DIR"] = os.environ["E2E_UV_CACHE"]
        w.forge.start()
        started.append(w.forge)
        studio_setup(w.forge, studio)
        yield w
    finally:
        for thing in reversed(started):
            try:
                thing.stop()
            except Exception as error:  # noqa: BLE001 - stop the rest anyway
                print(f"failed to stop {thing}: {error}")


def todo_launch(w: World, name: str, model_profile: str) -> str:
    """Launches a Todo chat as Studio's launch dialog does, with the model
    chosen in its one launch field. Returns the guild id."""
    body = w.forge.launch_body(name, {"task_orchestrator_llm": model_profile})
    guild_id = w.forge.launch(w.blueprints[TODO], body)
    w.forge.wait_running(guild_id)
    return guild_id


def ask(w: World, guild_id: str, text: str, model: str, recipients: list[dict] | None = None) -> dict:
    chat = w.forge.chat(guild_id)
    try:
        chat.wait_ready()
        chat.send_text(text, recipients)
        return chat.wait_for_text(f"E2E-REPLY model={model} text={text}", timeout=180)
    finally:
        chat.close()


def agent_named(guild: dict, name: str) -> dict:
    return next(agent for agent in guild["agents"] if agent["name"] == name)


# --- 1 and 2: the store, and installing Todo from it ----------------------------


def test_store_lists_the_signed_apps_and_implementations(world: World):
    store = world.forge.post(
        "/catalog/app-stores",
        {"url": world.site.url, "user_id": USER_ID, "organization_id": ORG_ID},
        params=world.forge.org(),
    )
    world.store_id = store["id"]

    apps = {app["app_id"]: app for app in world.forge.get("/catalog/app-stores/apps", params=world.forge.org())}
    assert {TODO, MULTI_LLM} <= set(apps)
    todo = apps[TODO]["stores"][0]["versions"][0]
    assert {need["key"] for need in todo["requires"]["needs"]} == {"llm", "filesystem", "router"}
    assert todo["signed_by"][0]["type"] == "ed25519"

    implementations = world.forge.get("/catalog/app-stores/dependencies", params=world.forge.org())
    assert {"ai.rustic.litellm-chat", "ai.rustic.filesystem-local", "ai.rustic.llm-router"} <= {
        i["id"] for i in implementations
    }
    assert all(i["signed_by"] and i["signed_by"][0]["type"] == "ed25519" for i in implementations)


def test_todo_installs_from_the_store_verified_and_approved(world: World):
    version = world.store_version(TODO)
    review = world.forge.post(
        f"/catalog/app-stores/{world.store_id}/apps/{TODO}/{version}/inspect",
        {"user_id": USER_ID, "organization_id": ORG_ID},
        params=world.forge.org(),
    )
    assert review["installable"], review["errors"]
    assert review["trust"]["status"] == "verified"
    assert review["trust_mode"] == "trusted"
    # The install review shows how each class runs: the app's LLMAgent from
    # its own entry, the platform's from Studio's.
    sources = {agent["class_name"].rsplit(".", 1)[-1]: agent["source"] for agent in review["agents"]}
    assert sources["LLMAgent"] == "app"
    assert sources["TodoListAgent"] == "host"

    world.install(TODO)
    installed = {app["app_id"]: app for app in world.forge.get("/catalog/apps", params=world.forge.org())}
    assert installed[TODO]["source"] == "store"
    assert installed[TODO]["signer"]["trust_status"] == "verified"
    needs = {need["key"]: need for need in installed[TODO]["needs"]}
    assert needs["llm"]["type"] == LLM and not needs["llm"]["shared"]
    assert needs["filesystem"]["shared"]


# --- 3: the launch preflight asks for an unbound need ----------------------------


def test_preflight_with_launch_defaults_asks_for_an_llm(world: World):
    # Todo's model launch field is optional and names no profile, so with
    # nothing chosen and nothing bound the preflight asks for a binding,
    # offering the app's preferred implementation.
    status, preflight = world.forge.request(
        "POST",
        f"/catalog/blueprints/{world.blueprints[TODO]}/guilds/preflight",
        world.forge.launch_body("Todo defaults"),
        check=False,
    )
    assert status == 200, preflight
    kinds = {(r["kind"], (r.get("dependency") or {}).get("key")) for r in preflight["requirements"]}
    assert ("dependency", "llm") in kinds
    need = next(r for r in preflight["requirements"] if (r.get("dependency") or {}).get("key") == "llm")
    assert need["dependency"]["preferred_implementation"] == "ai.rustic.litellm-chat", need


def test_preflight_reports_a_dependency_requirement_for_an_unbound_need(world: World):
    # A Studio with a local model binds llm through the launch field; the need
    # nothing binds on a fresh Studio is one with no org default yet. Todo's
    # shared filesystem has Studio's default, so remove it for this check.
    world.profile("e2e_model_a", TEST_IMPL, MODEL_A, "E2E model A")
    # The Request Sorter's router, and the router's own model. The fake model's
    # answers aren't routes, so every request takes the default: the orchestrator.
    world.forge.put(
        "/catalog/dependency-profiles/e2e_router",
        {"implementation_id": "ai.rustic.llm-router", "display_name": "E2E router", "properties": {}},
        params=world.forge.org(),
    )
    world.bind("router", ROUTER, "e2e_router")
    world.bind("router_llm", LLM, "e2e_model_a")
    world.unbind("filesystem", FS)
    try:
        preflight = world.forge.preflight(
            world.blueprints[TODO], world.forge.launch_body("Todo unbound", {"task_orchestrator_llm": "e2e_model_a"})
        )
        assert not preflight["ready"]
        dependencies = [r for r in preflight["requirements"] if r["kind"] == "dependency"]
        assert [r["dependency"]["key"] for r in dependencies] == ["filesystem"], preflight
        need = dependencies[0]["dependency"]
        assert need["provided_type"] == FS and need["shared"]
        assert need["app_id"] == TODO
        assert dependencies[0]["action"]["kind"] == "bind_dependency"
    finally:
        world.bind("filesystem", FS, PRESET_DEFAULTS["filesystem"])


# --- 4 and 5: bind through the API, launch, and chat ----------------------------


def test_todo_runs_locked_on_the_bound_fake_model(world: World):
    # A profile of the test implementation, the organization's default for llm.
    world.bind("llm", LLM, "e2e_model_a")
    bindings = world.forge.get("/catalog/dependency-bindings", params=world.forge.org())
    assert any(b["key"] == "llm" and b["level"] == "org" and b["profile_id"] == "e2e_model_a" for b in bindings)

    body = world.forge.launch_body("Todo e2e", {"task_orchestrator_llm": "e2e_model_a"})
    preflight = world.forge.preflight(world.blueprints[TODO], body)
    assert preflight["ready"], preflight
    assert not [r for r in preflight["requirements"] if r["kind"] == "dependency"]

    guild_id = todo_launch(world, "Todo e2e", "e2e_model_a")
    world.first_todo_guild = guild_id
    reply = ask(world, guild_id, "Show me all my tasks", MODEL_A)
    assert reply["sender"]["name"] == "Task Orchestrator"
    assert world.fake.models_asked()[-1] == MODEL_A

    guild = world.guild(guild_id)
    version = world.store_version(TODO)
    # The blueprint's agents, platform classes included, run from the app's
    # locks. (The user's proxy, added when the chat opens, and the guild
    # manager are the platform's own.)
    for name in ("Task Orchestrator", "Todo Agent", "Gateway"):
        agent = agent_named(guild, name)
        assert agent["forge_app"] == {"id": TODO, "version": version}, name
        assert agent["forge_lock"]["app"] == TODO and agent["forge_lock"]["sha256"], name
    orchestrator = agent_named(guild, "Task Orchestrator")
    assert orchestrator["forge_lock"]["file"] == "locks/llm-agent.txt"
    assert orchestrator["forge_lock"]["resolvers"] == ["rusticai-litellm==1.5.1"]
    llm = orchestrator["dependency_map"]["llm"]
    assert llm["class_name"] == "rustic_ai.litellm.agent_ext.llm.LiteLLMResolver"
    assert llm["properties"]["model"] == f"hosted_vllm/{MODEL_A}"
    # The resolved shared binding is recorded in the guild spec.
    assert guild["dependency_map"]["filesystem"]["properties"]["asynchronous"] is False
    # Every app agent ran in an environment built from its lock, not re-resolved.
    for name in ("Task Orchestrator", "Todo Agent"):
        assert world.environment_for(agent_named(guild, name))["status"] == "locked", name


# --- 6: changing bindings -------------------------------------------------------


def test_an_org_default_changes_to_another_profile_in_place(world: World):
    world.profile("e2e_model_b", TEST_IMPL, MODEL_B, "E2E model B")
    world.bind("llm", LLM, "e2e_model_b")


def test_a_new_chat_follows_the_changed_org_default_and_launch_still_wins(world: World):
    world.profile("e2e_model_b", TEST_IMPL, MODEL_B, "E2E model B")
    # Changed by removing and adding again (the test above changes one in
    # place).
    for key, provided_type, profile_id in (
        ("llm", LLM, "e2e_model_b"),
        ("filesystem", FS, "filesystem"),  # the asynchronous preset
    ):
        world.unbind(key, provided_type)
        world.bind(key, provided_type, profile_id)

    guild_id = todo_launch(world, "Todo e2e 2", "e2e_model_a")
    guild = world.guild(guild_id)
    assert guild["dependency_map"]["filesystem"]["properties"]["asynchronous"] is True
    # The launch field's choice wins over the organization's default.
    ask(world, guild_id, "What's my next task?", MODEL_A)
    assert MODEL_B not in world.fake.models_asked()

    # A chat keeps the bindings it was created with.
    first = world.guild(world.first_todo_guild)
    assert first["dependency_map"]["filesystem"]["properties"]["asynchronous"] is False


def test_an_app_binding_wins_over_the_org_default(world: World):
    world.forge.put(
        "/catalog/dependency-profiles/e2e_files",
        {
            "implementation_id": "ai.rustic.filesystem-local",
            "display_name": "E2E files",
            "properties": {
                # Forge keeps it under its own workspaces folder.
                "path_base": "e2e-files",
                "protocol": "file",
                "storage_options": {"auto_mkdir": True},
                "asynchronous": False,
            },
        },
        params=world.forge.org(),
    )
    world.bind("filesystem", FS, "e2e_files", app_id=TODO)
    world.bind("llm", LLM, "e2e_model_b", app_id=TODO)
    bindings = world.forge.get("/catalog/dependency-bindings", params=world.forge.org({"app_id": TODO}))
    assert {(b["level"], b["key"], b["profile_id"]) for b in bindings} >= {
        ("app", "filesystem", "e2e_files"),
        ("app", "llm", "e2e_model_b"),
    }

    guild_id = todo_launch(world, "Todo e2e 3", "e2e_model_a")
    guild = world.guild(guild_id)
    assert guild["dependency_map"]["filesystem"]["properties"]["path_base"].endswith("/workspaces/e2e-files")
    ask(world, guild_id, "Add a task to review the pull request", MODEL_A)


def test_a_launch_with_defaults_uses_the_app_binding_for_llm(world: World):
    # With the launch field left empty, the app binding for llm reaches the
    # Task Orchestrator (and wins over the organization's default).
    body = world.forge.launch_body("Todo defaults 2")
    guild_id = world.forge.launch(world.blueprints[TODO], body)
    world.forge.wait_running(guild_id)
    ask(world, guild_id, "Mark task as done", MODEL_B)


# --- 7: Multi-LLM's /add-agent --------------------------------------------------


def test_multi_llm_add_agent_runs_locked_with_its_own_model_and_environment(world: World):
    world.install(MULTI_LLM)
    world.profile("e2e_alt", TEST_IMPL_ALT, MODEL_ALT, "E2E Alt Model")

    body = world.forge.launch_body(
        "Multi-LLM e2e",
        {"model_1": "e2e_model_a", "model_2": "e2e_model_a", "dynamic_models": ["e2e_model_a", "e2e_alt"]},
    )
    guild_id = world.forge.launch(world.blueprints[MULTI_LLM], body)
    world.multi_llm_guild = guild_id
    world.forge.wait_running(guild_id)

    chat = world.forge.chat(guild_id)
    try:
        chat.wait_ready()
        chat.send_text("/add-agent")
        form = chat.wait_for(lambda m: m.get("format") == "FormFormat", 120, "the /add-agent form")
        models = form["data"]["schema"]["properties"]["model"]["enum"]
        assert "E2E Alt Model" in models, models
        chat.send_form(
            {"name": "Alt Reviewer", "model": "E2E Alt Model", "system_prompt": "Review the answers."},
            form.get("id"),
        )
        chat.wait_for_text("Alt Reviewer is ready", timeout=300)

        guild = world.guild(guild_id)
        added = agent_named(guild, "Alt Reviewer")
        model_agent = agent_named(guild, "Model 1")
        assert added["forge_app"] == {"id": MULTI_LLM, "version": world.store_version(MULTI_LLM)}
        assert added["forge_lock"]["sha256"] == model_agent["forge_lock"]["sha256"]
        assert added["forge_lock"]["resolvers"] == ["rusticai-litellm==1.5.0"]
        assert added["dependency_map"]["llm"]["properties"]["model"] == f"hosted_vllm/{MODEL_ALT}"
        added_env = world.environment_for(added)
        assert added_env["status"] == "locked"
        # Another implementation, another resolver package: its own environment.
        assert added_env["key"] != world.environment_for(model_agent)["key"]

        text = "@Alt Reviewer what do you think?"
        chat.send_text(text, [{"id": added["id"], "name": added["name"]}])
        reply = chat.wait_for_text(f"E2E-REPLY model={MODEL_ALT} text={text}", timeout=180)
        assert reply["sender"]["name"] == "Alt Reviewer"

        # The launch-time models still answer through their own binding.
        chat.send_text("Why is the sky blue?")
        chat.wait_for_text(f"E2E-REPLY model={MODEL_A} text=Why is the sky blue?", timeout=180)
    finally:
        chat.close()


def test_ensure_agent_refuses_a_class_the_app_does_not_define(world: World):
    # The guild manager's API for adding an agent, which /add-agent goes
    # through: an added agent must be one of its app's classes.
    assert world.multi_llm_guild, "the Multi-LLM step did not launch a chat"
    status, body = world.forge.request(
        "POST",
        f"/manager/guilds/{world.multi_llm_guild}/agents/ensure",
        {
            "version": "1",
            "agent_spec": {
                "id": "e2e-stranger",
                "name": "Stranger",
                "description": "Not one of Multi-LLM's classes.",
                "class_name": "rustic_ai.serpapi.search.WebSearchAgent",
                "properties": {},
            },
            "dependency_profiles": [],
        },
        check=False,
    )
    assert status == 422, body
    assert "is not one of app ai.rustic.multi-llm" in json.dumps(body)
