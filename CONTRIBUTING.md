# Contributing

This guide is for people who add or change apps in this repository. For how
a release is made and published, see [RELEASING.md](RELEASING.md).

## Prerequisites

- **Forge CLI**, 0.10.0 or later: the first release that packs schema 2
  apps (agent entries with typed needs) and dependency implementations
  (`forge dep`). Download it from
  [rustic-ai/forge releases](https://github.com/rustic-ai/forge/releases)
  and put `forge` on your `PATH`, or point the Makefile at it with
  `FORGE=/path/to/forge`.
- **uv**. `forge app pack` uses it to lock each agent's Python packages.
  CI uses uv 0.13.12.
- **Python 3**. The scripts in `tools/` use only the standard library,
  except `tools/registry_entries.py`, which needs PyYAML. Set `PYTHON` if
  `python3` isn't the one you want. The tests in `tests/` also need
  `jsonata-python`, `rusticai-core` and PyYAML, and the Todo flow's tests
  `rusticai-llm-agent` and `pytest` (see
  [Running the checks CI runs](#running-the-checks-ci-runs) for a `uv`
  command that brings them).
- **make** and **git**.
- **gh**, signed in, for `make releases`, `make unreleased` and
  `make check-versions`.
- **Optional:** a [rustic-ui](https://github.com/rustic-ai/rustic-ui)
  checkout next to this repository, for `make check-host`, and Node with DiceBear 9.4.3 (rustic-ui's
  `node_modules` has it) for `make store-icons`.

Packing needs network access the first time, to resolve and download agent
packages. After that a warm uv cache is enough.

## Setup

```bash
git clone https://github.com/rustic-ai/rustic-apps.git
cd rustic-apps
git fetch --tags   # make check-versions compares apps with the release tags
make validate
```

If you work from a fork, also fetch the tags of `rustic-ai/rustic-apps`.
`make unreleased` and `make check-versions` compare with the releases of
`REPO`, which defaults to `rustic-ai/rustic-apps`, and `check-versions`
needs those release tags in your clone.

## Repository layout

```
apps/<app>/              one folder per app (see "How an app is built")
implementations/         dependency implementations Rustic Studio ships and
                         the store publishes, every released version of each
                         as <id>-<version>.yaml (see "Dependency implementations")
host/                    copies of Rustic Studio's platform registry and trust store
store/                   Rustic AI's app store site, built by store.yml
tests/                   blueprint route tests, app checks, and the Todo Guild eval
tools/                   scripts behind the Makefile targets
Makefile                 every local command; `make` targets loop over apps/
.github/workflows/       check.yml, release.yml, store.yml
.github/actions/forge/   installs a verified Forge CLI in CI
.github/CODEOWNERS       required reviewers
```

`dist/` (packages) and `build/` (release lists, blueprints for the tests) are generated
and ignored by git. `make clean` removes both.

## How an app is built

Each folder under `apps/` is one app:

```
apps/<app>/
  rustic-app.yaml        manifest: id, version, listing, engines, blueprint
  listing/description.md long description shown before install
  blueprint/guild.yaml   the GuildSpec, split into modular YAML
  blueprint/...          agents, routes, launch form, intro
  prompts/               prompts pulled in with !code
  assets/                icon and screenshots
  registry.yaml          an entry for every agent class the app runs
```

`apps/starter-chat` is the reference. It has every common part:

- `rustic-app.yaml` sets `schema: 2`, the `id` (reverse-DNS), `version`,
  `publisher`, `license`, `created`, the `listing` (name, tagline,
  descriptions, `great_for`, category, tags, icon), `engines.forge`, and
  the `blueprint` section (`entry`, `exposure`, `intro`, `starter_prompts`).
- `created` is the day the app was first made, as `YYYY-MM-DD`. It stays
  the same across versions; the store shows it on the app's page. `pack`
  copies it into the package and stamps the time of the build as
  `updated_at` (or `SOURCE_DATE_EPOCH`, when set, so a rebuild gives the
  same bytes). `pack` refuses a creation date after the build.
- `blueprint/guild.yaml` is the guild spec. It includes the launch form,
  the agents and the routes.
- `blueprint/launch-form.yaml` is the form shown at launch. Fields with
  `x-rustic-profile` pick a dependency profile (such as a model) and bind
  it to one agent's dependency. Only a need the agent uses at agent scope
  can be bound this way: `pack` refuses a field for a shared (guild- or
  organization-scoped) need, such as `LLMAgent`'s `filesystem`, which is
  bound once for every agent. Values in `{{double braces}}` elsewhere
  in the blueprint come from this form.
- `blueprint/agents/<agent>.yaml` holds one agent each.
- `blueprint/routes.yaml` holds the routing steps; JSONata handlers live in
  `blueprint/routes/`.
- `prompts/` holds long prompts, and `assets/` the icon.

The apps first converted from Studio's old seed blueprints follow the same
shape. Their JSONata handlers are named
`blueprint/routes/<step>-<agent>-<message>.jsonata`.

Blueprint YAML can use two tags:

- `!include file.yaml` inserts another YAML file.
- `!code file.md` inserts a text file as a string (prompts, JSONata).

Paths are relative to the file that uses them and must stay inside the app
folder.

### Agents and their needs

`registry.yaml` has an entry for every agent class the blueprint uses,
except the platform's (`rustic_ai.core`, `rustic_ai.forge`, in
`host/forge-agent-registry.yaml`): how to run it (`runtime`, `package`,
`with_dependencies`) and what it may reach (`network`, `filesystem`).
`pack` installs each entry's packages, imports the class, and writes the
needs it reads (each dependency key, its type and the scopes it is used
at) and the class's catalog entry into the package.

An app never chooses how a need is met: the host binds each need to a
profile of a dependency implementation (see
[Dependency implementations](#dependency-implementations)). So:

- a blueprint has no `dependency_map`; name the implementation you'd suggest
  under `preferred_implementation` in `rustic-app.yaml`, by need key, and
  Studio offers it first;
- an entry's `with_dependencies` leaves out resolver packages, which the host
  installs when a need is bound. `validate` warns about one; keep it only
  when the agent's plugins import the package (the Data Analyst's ReAct
  agent does);
- a need whose class or plugin leaves it untyped gets its type under
  `needs:` in `rustic-app.yaml`, by class or blueprint agent name:

  ```yaml
  needs:
    rustic_ai.showcase.paper_banana.PaperBananaCoordinatorAgent:
      filesystem: fsspec.implementations.dirfs.DirFileSystem
    "Assistant":
      uniko: uniko._uniko.Agent
  ```

  `pack` refuses an untyped need, and says which.

- a need the app's agents can only use with some profiles states the
  capabilities a profile must have, in the mapping form, and a binding
  without them is asked again at launch. The Researcher's VectorAgent reads
  files synchronously:

  ```yaml
  needs:
    "Knowledge Base":
      filesystem:
        type: fsspec.implementations.dirfs.DirFileSystem
        capabilities: [synchronous]
  ```

  The capabilities come from the implementation and the preset a profile
  was made from (`filesystem_sync` in `ai.rustic.filesystem-local` has
  `synchronous`).

A launch form field (`x-rustic-profile` with an `agent_dependency` target)
may bind only a need its agent uses at agent scope, such as each model's
`llm`. A need used at guild or organization scope anywhere (VectorAgent's
`vectorstore`, `filesystem` and `textsplitter`, LLMAgent's `filesystem`) is
shared by every agent and bound once, in Studio; Forge refuses a launch
field that binds one. `make app-tests` checks every app for it.

A model launch field is an optional, per-launch choice: leave it out of
`required` and give it no `default`. Left empty, the need falls through to
the app's binding or the organization's default, and the launch preflight
asks for a binding when there is neither, offering the app's
`preferred_implementation` first. A required field, or a default naming a
profile id such as `llm` (which only some hosts have), binds the need at
launch level instead: the app and organization bindings never reach the
agent, and Forge refuses the launch when no profile has that id. Name the
implementation the app is meant to run with in `preferred_implementation`
(`llm: ai.rustic.litellm-chat`). `make app-tests` checks it.

An agent class that does something outside the chat window (opens a window,
keeps a browser profile between chats) declares it on the class, as
`rustic_effects`, in the same shape as an implementation's `effects` (see
[Effects](#effects)). `pack` reads it when it imports the class and writes it
on the entry as `effects`, raising the app's `engines.forge` to 0.11.0; don't
write `effects` in `registry.yaml` yourself, except for a docker or binary
agent `pack` can't import. The Web Reader (`PlaywrightScraperAgent`) declares
its own. Forge asks the chat's owner about them, at install and at launch.

Every `package` and `with_dependencies` item pins an exact version (`==`):
`make check-registries` fails on one that doesn't.

Several apps run the same class (LLMAgent is in most of them), each with its
own copy of the entry. `make check-registries` also fails when the copies
differ, unless `tools/registry-differences.yaml` lists the class, the apps
and why. To move a package to a new version in every app:

```bash
python3 tools/registry_entries.py pin rusticai-llm-agent==1.5.3
```

It prints the apps it changed; bump each one's version.

## Commands

The Forge commands for one app:

```bash
forge app init apps/my-app --template chat --id com.example.my-app --name "My App"
forge app validate apps/my-app
forge app pack apps/my-app -o dist
forge app inspect dist/com.example.my-app-0.1.0.rustic
forge app install dist/com.example.my-app-0.1.0.rustic --server http://localhost:9090
```

`validate` and `pack` also need the host configuration (see
[Host configuration](#host-configuration)); the Makefile passes it for you.

The Makefile runs them for every app, or for the folders in `APPS`:

| Target | What it does |
| --- | --- |
| `make validate` | Validates every app against the host configuration. |
| `make pack` | Writes `dist/<id>-<version>.rustic` for every app, with locks, an SBOM and the needs read from each agent class. |
| `make pack-deps` | Writes `dist/<id>-<version>.rdep` for every implementation version in `implementations/` (`DEPS` picks files). |
| `make sbom` | Lists the packages of every package in `dist/`. |
| `make install` | Installs the packages in `dist/` into the Forge at `SERVER` (default `http://localhost:9090`). |
| `make prune-dist` | Removes packages in `dist/` that a newer version of the same id supersedes. `make pack` and `make pack-deps` warn about them, and `make blueprints` uses the highest version. |
| `make sign` / `make verify` | Sign and check the packages and implementations in `dist/`. See [RELEASING.md](RELEASING.md#signing-by-hand). |
| `make check-host` | Compares `host/` and `implementations/` with Studio's files, then runs `check-implementations`. |
| `make check-implementations` | Fails if an implementation version differs from the same id and version at `BASE` (default `main`), or a file isn't named `<id>-<version>.yaml`. |
| `make check-registries` | Fails if an entry's `package` or `with_dependencies` lacks an exact `==` pin, or if two apps' entries for one agent class differ without a reason in `tools/registry-differences.yaml`. |
| `make blueprints` | Writes each packed app's blueprint to `build/blueprints/<app id>.json`, and its manifest and catalog to `build/packages/<app id>/`. |
| `make route-tests` | Runs the blueprint route tests in `tests/` against those blueprints. |
| `make app-tests` | Checks every packed app's launch fields, routes, registry entries and dependency choices (`tests/test_app_blueprints.py`). |
| `make todo-tests` | Runs the Todo flow's contract tests with a scripted model (`tests/todo_react/`). |
| `make e2e` | Runs the end-to-end test against a Forge set up as Studio sets it up (`tests/e2e/`). See [End-to-end test](#end-to-end-test). |
| `make releases` | Writes `REPO`'s releases to `build/releases.jsonl`. |
| `make unreleased` | Lists the apps whose version no release has published. |
| `make unreleased-deps` | The same for implementations. |
| `make unlisted` | Lists the apps `store/store.yaml` leaves out. |
| `make check-versions` | Fails if a published app or implementation changed without a version bump, or a published implementation version is missing. |
| `make check-floors` | Fails if an app version the next release publishes pins a package newer than an older implementation version does, without `engines.forge` requiring 0.11.0. See [Forge floor](#forge-floor-for-apps-past-an-older-implementation-version). |
| `make store-tests` | Fails if `store/_data/` doesn't describe an agent class or key an app uses. |
| `make store-icons` | Writes the icon Studio draws for each app to `store/assets/app-icons`. |
| `make clean` | Removes `dist/` and `build/`. |

To work on one app only:

```bash
make validate APPS=apps/my-app
make pack APPS=apps/my-app
```

`make sign`, `make verify`, `make sbom` and `make install` work on every
package already in `dist/` and fail if there are none. They never repack,
so a signed package stays signed. Old packages in `dist/` are included too:
run `make clean` first when that matters.

## Adding a new app

1. Start from the chat template, the only one Forge has:

   ```bash
   forge app init apps/my-app --template chat --id ai.rustic.my-app --name "My App" --publisher "Rustic AI"
   ```

   Use an id under `ai.rustic.`. The trust store only vouches for
   `ai.rustic.` ids, so the release workflow's verify step fails on any
   other id.

2. Edit `rustic-app.yaml`: the listing, `version`, and the `blueprint`
   section. Pick a starting version, such as `0.1.0` or `1.0.0`. `init`
   sets `created` to today; leave it as it is from then on.

3. Build the blueprint under `blueprint/`: agents in `blueprint/agents/`,
   routes in `blueprint/routes.yaml`, the launch form in
   `blueprint/launch-form.yaml`, prompts in `prompts/`. Add an entry to
   the app's `registry.yaml` for every agent class it uses that isn't the
   platform's (see [Agents and their needs](#agents-and-their-needs)).

4. Validate and pack it:

   ```bash
   make validate APPS=apps/my-app
   make pack APPS=apps/my-app
   make sbom
   ```

5. Test it in Rustic Studio (see
   [Testing an app in Rustic Studio](#testing-an-app-in-rustic-studio)).

6. Write the icon the store shows when the app has none of its own, and
   commit it:

   ```bash
   make store-icons DICEBEAR=../rustic-ui/node_modules
   git add store/assets/app-icons/ai.rustic.my-app.svg
   ```

   It writes `store/assets/app-icons/<app id>.svg` for every app in
   `apps/`. With DiceBear 9.4.3 the files for existing apps come out the
   same; it warns if your DiceBear is another version.

7. Add a row for the app to the **Apps** table in [README.md](README.md).

8. If the app isn't ready to be published, add it under `unlisted` in
   `store/store.yaml` (see
   [Keeping an app unpublished](#keeping-an-app-unpublished)).

9. Open a pull request. The check workflow's summary should list the new
   app under "Next release".

## Changing an app and bumping its version

Bump `version` in an app's `rustic-app.yaml` whenever the app changes,
anywhere in its folder. A release publishes each app version once, and the
check workflow fails a pull request that changes a published app without a
new version. Forge installs each version once too; installing the same id
and version again is refused.

The check compares each published app's folder with the release tag that
published its version (`git diff <tag> HEAD -- apps/<app>`). Any difference
counts, including comments and whitespace.

Installing a newer version doesn't change existing chats: each chat stays on
the version it was launched from until the person who started it updates it.
New chats use the newest installed version. Agents an update keeps keep their
memory, so a new version of an agent must read what its earlier versions
wrote.

Say what changed in `listing.release_notes`. Rustic shows it when people
install the new version and when they update a chat to it:

```yaml
listing:
  name: Starter Chat
  release_notes: |
    Answers now cite their sources.
```

When `release_notes` is set and `engines.forge` isn't, `forge app pack` adds
`engines.forge: ">=<its own version>"`, so a Forge too old to show the notes
refuses the package instead of ignoring them.

To see what the next release would publish:

```bash
make -s unreleased
```

## Keeping an app unpublished

To keep an app in `apps/` without publishing it, add its id under
`unlisted` in `store/store.yaml`, with the reason, and merge:

```yaml
unlisted:
  ai.rustic.ui-component-demo: For trying UI components while developing.
```

Write one `<app id>: <reason>` line per app; `tools/release_plan.py` refuses
any other form.

Releases don't pack it (`make unlisted` lists these apps, and the check
workflow's summary names them), and the store leaves it out, including
versions an earlier release published: they stay in that release, but
Studio no longer sees them. People who installed it keep it, without
updates. The check, `make validate` and `make pack` still cover it. To
publish it again, remove it from the list; the next release packs it if
its version hasn't been published. `unlisted` needs Forge 0.9.2 or later,
which the store workflow uses once it's released.

## Locks and SBOM

`forge app pack` locks the Python packages each agent runs. For every agent
environment it resolves the agent's packages with uv and writes
`locks/<agent>.txt`, every line pinned with hashes, plus one CycloneDX SBOM,
`sbom.cdx.json`, for the whole package. Packages that Rustic itself provides
(`rusticai-forge`, `rusticai-core` and their dependencies) are listed in the
SBOM as provided by the host and left out of the locks. Forge then installs
exactly the locked packages, with hashes checked, when the app launches.

Pack also checks the blueprint for mistakes, and checks more than
`forge app validate`, which never runs Python. It refuses a setting nothing
reads (such as `route_time` for `route_times`), a broken expression, and a
route for an agent or a method that doesn't exist. Keep notes in YAML
comments, not in made-up keys. This needs a Forge newer than 0.12.0 and a
`rusticai-core` newer than 1.5.8. With an older core, pack warns that the
blueprint wasn't checked.

Locks are not kept in the repository. They are written into each package
every time it is packed, so to regenerate them, pack again:

```bash
make pack                       # every app
make pack APPS=apps/my-app      # one app
```

Packing needs network access the first time. `make pack PACK_FLAGS=--no-lock`
packs without locks; such apps resolve their packages at launch, as before.
Release builds always lock.

To read a package's SBOM:

```bash
make sbom                                                          # every package in dist/
forge app sbom dist/ai.rustic.starter-chat-0.1.0.rustic            # packages and licences
forge app sbom dist/ai.rustic.starter-chat-0.1.0.rustic --check    # plus known vulnerabilities (OSV)
```

`--check` sends package names and versions to osv.dev.

## Running the checks CI runs

The check workflow (`.github/workflows/check.yml`) runs on every pull
request to `main` and every push to `main`. Its one job, `apps`, runs these
steps, which you can run locally in the same order:

```bash
git fetch --tags
make check-versions   # a published app changed without a version bump?
make check-implementations BASE=origin/main   # a changed implementation kept its version?
make check-effects BASE=origin/main   # an effect changed without a version, or dropped? (PyYAML)
make -s unreleased    # what the next release would publish
make -s unlisted      # apps the store leaves out
make check-registries # the apps' copies of shared agent entries match (PyYAML)
make store-tests      # the store's data describes every app's agents and keys (PyYAML)
make validate         # every app validates against host/
make pack             # every app packs, with locks
make pack-deps        # every implementation version packs (Forge 0.10.0 or later)
make check-floors     # an app pinning past an older implementation version requires Forge 0.11.0? (PyYAML)
make blueprints       # the packed blueprints, manifests and catalogs, for the tests
uv run --no-project --python 3.13 --with jsonata-python==0.7.2 --with rusticai-core==1.5.7 --with rusticai-llm-agent==1.7.0 --with rusticai-router==0.1.0 \
  make route-tests app-tests PYTHON=python
uv run --no-project --python 3.13 --with rusticai-core==1.5.7 --with rusticai-llm-agent==1.7.0 --with rusticai-router==0.1.0 \
  --with pytest==8.4.2 make todo-tests PYTHON=python
```

The Todo flow's tests boot the guild in-process with a scripted model, so
they need no model server or keys. Its live-model eval,
`tests/todo_react/run_eval.py`, needs a model server and is run by hand
(see `tests/todo_react/README.md`). Both bind the guild's needs from
`tests/todo_react/bindings.yaml`, a test bindings file in Forge's format,
not from Studio.

CI also installs Forge with `.github/actions/forge`: the latest Forge
release, or the version in the `FORGE_VERSION` repository variable (see
[RELEASING.md](RELEASING.md#forge-in-ci)).

One check is not in CI because it needs a rustic-ui checkout. Run it when
you touch `host/` or `implementations/`:

```bash
make check-host
```

### End-to-end test

`make e2e` runs `tests/e2e/test_studio_live.py`. It builds Forge from
source and starts it the way Rustic Studio does, with Studio's registry,
implementations and platform catalog. Then it:

1. packs Todo, Multi-LLM and the implementations they need, signs them
   with a throwaway key it trusts, exports a store and serves it on
   127.0.0.1;
2. installs the apps from that store into a fresh Forge home;
3. runs the launch preflight and checks for a `dependency` requirement;
4. binds profiles of a fake model to the org and to the app;
5. chats with Todo and checks each agent's `forge_app` and `forge_lock`,
   and which binding wins;
6. adds an agent with Multi-LLM's `/add-agent` from another
   implementation.

The model is a fake OpenAI-compatible server on 127.0.0.1, set up by the
test implementations in `tests/e2e/fixtures/implementations/`. No API
keys or network models are used. A run takes about 2 minutes once uv's
cache holds the agents' packages.

It needs uv, Python 3.13, Go, a Forge checkout and a rustic-ui checkout,
and skips with a message when one is missing:

```bash
make e2e                                    # ../forge and ../rustic-ui
make e2e FORGE_SRC=~/src/forge STUDIO_RESOURCES=~/src/rustic-ui/electron-resources
E2E_KEEP=1 make e2e                         # keep the temporary Forge home and store
PYTEST_ARGS="-k multi_llm" make e2e         # pytest arguments
```

`E2E_UV_CACHE` picks the uv cache for the agents' environments (default:
uv's own). Forge's log is copied to `build/e2e/forge.log`.

It is not in CI: Studio's resources are in the private rustic-ui
repository, and it needs Forge features newer than the latest Forge
release.

## Testing an app in Rustic Studio

1. Pack the app. `PACK_FLAGS=--no-lock` is faster while you iterate:

   ```bash
   make pack APPS=apps/my-app
   ```

2. In Rustic Studio, open the App Store, click **Install from file…** and pick
   `dist/<id>-<version>.rustic`. Or install it into a running Forge from the
   command line:

   ```bash
   forge app install dist/ai.rustic.my-app-0.1.0.rustic --server http://localhost:9090
   make install SERVER=http://localhost:9090   # every package in dist/
   ```

3. Launch it and try it in a chat.

A local package is unsigned. In Forge's default app trust mode, `warn`, it
installs with a warning in the install review. In the `signed` and
`trusted` modes it is refused unless you sign it (see
[RELEASING.md](RELEASING.md#signing-by-hand)).

Forge installs each id and version once. To install a change again, give
it a new version first.

## Host configuration

`host/` holds copies of Rustic Studio's files from
`rustic-ui/electron-resources/rustic-forge-conf/`, and the Makefile uses them
by default:

| File | Makefile variable | Used by |
| --- | --- | --- |
| `host/forge-agent-registry.yaml` | `REGISTRY` | `validate`, `pack` |
| `implementations/` | `IMPLEMENTATIONS` | `validate`, `pack` |
| `host/trusted-publishers.yaml` | `TRUST` | `verify`, and the release workflow |

The registry holds only the platform's agents. An app may use them but not
replace them; every other class comes from the app's own `registry.yaml`.
`implementations/` tells `validate` and `pack` which packages are resolver
packages. Studio ships the same folder as its built-in implementations.

When Studio changes any of these, copy them over in the same change. To
check, with a rustic-ui checkout next to this repo (or anywhere, with
`STUDIO_CONF`):

```bash
make check-host
make check-host STUDIO_CONF=~/src/rustic-ui/electron-resources/rustic-forge-conf
```

It prints a diff and fails if any file differs.

`host/trusted-publishers.yaml` decides which signatures count as Rustic AI.
A change to it needs a code owner's review; once merged, run the store
workflow by hand to republish the store.

## Dependency implementations

A dependency implementation is a resolver class with its pinned package,
the type it provides, the needs it injects itself, and ready-made profiles
(presets). Studio binds an app's needs to profiles of these. Each file in
`implementations/` is one version of one, named `<id>-<version>.yaml`
(`ai.rustic.uniko-memory-1.1.3.yaml`):

```yaml
id: ai.rustic.uniko-memory
version: 1.1.3
display_name: Uniko cognitive memory
publisher: Rustic AI
class_name: rustic_ai.uniko_agent.resolver.UnikoResolver
provided_type: uniko.Agent
package: rusticai-uniko-agent==0.1.2
# Forge 0.11.0 or later reads a preset's default.
engines:
  forge: '>=0.11.0'
properties_schema:
  type: object
  additionalProperties: false
  properties:
    storage_path:
      type: [string, 'null']
      title: Storage path
      description: Where the store is kept in the agent's filesystem; null keeps it in memory.
      default: null
    # ...
  required: []
needs:
  - key: filesystem
    type: fsspec.implementations.dirfs.DirFileSystem
presets:
  - id: uniko_local
    default: true
    display_name: Uniko memory (no LLM)
    properties:
      storage_path: ./memory
```

`publisher` is who publishes the implementation; the store lists it, as it
does an app's, and lists the signer's name for a file that names none.

A preset's `id` is the profile id Studio creates from it (`llm_openai`,
`uniko_local`). A launch field never names one as its default: `forge app
validate` refuses it, and a field left unchanged follows the app's and
organization's defaults. Credentials go under `requirements`, never in
properties.

`default: true` on one preset makes it the system default for the
implementation's `provided_type`: the profile a need of that type gets when
no app or organization default covers it (`filesystem_sync`, `search`,
`uniko_local`). One preset per implementation may carry it. Models,
embeddings and key-value stores carry none; the host's Forge configuration
supplies those. `per_key: true` on an implementation says the objects its
resolver makes keep their storage by organization, guild and agent, not by
key (the local filesystem, the vector store, every key-value store), so a
type or system default serves only one key of that type per agent. An
implementation using either sets `engines.forge` to `'>=0.11.0'`; Forge's
parser refuses fields it doesn't know.

`properties_schema` is the JSON schema (draft 2020-12, written as YAML) of a
profile's properties: the resolver's constructor arguments, with a type,
title, description and default for each, enums where the values are fixed,
and `required`. Forge refuses a profile whose properties don't fit it.
`make check-properties` (in CI) fails unless every implementation has one,
every preset's properties fit it, and it declares no credential such as an
`api_key`.

Studio ships this folder as its built-in implementations, and each release
publishes the implementation versions no release has published, as signed
`.rdep` packages the store lists. This folder is the source: change an
implementation here, then copy the folder to Studio's
`electron-resources/rustic-forge-conf/implementations/` (`make check-host`
compares them).

The folder keeps every released version of each implementation, one file
per version. A profile names one version, its saved version, but Forge 0.11.0
and later bind each agent to the stored version whose package fits the
agent's lock: the saved one if it fits, else the newest that does. So an app
version that pins an older package keeps launching after a newer
implementation version is stored, as long as the older version is stored
too. Therefore:

- To change an implementation, add a file with a new `version`, and leave
  the earlier files as they are. A host keeps the version it has, so this
  holds for a version no release has published too: `make
  check-implementations` (in CI, against the branch a pull request
  targets) fails when a file differs from the same id and version there,
  and when a file's name isn't its id and version.
- Never edit or remove a released version's file. `make check-versions`
  (in CI) fails when a version a release published is missing, or differs
  from what it published (restore it with `git show <tag>:<path>`). An
  unpublished version you replace with a newer one may go.
- A release publishes only the versions no release has published (`make -s
  unreleased-deps`), so the files of earlier versions are never packed
  again.

A preset's `capabilities` are added to the implementation's in every profile
made from it, and a need that asks for capabilities is satisfied only by a
profile that has them all.

### Effects

An implementation whose resolver does something outside the chat window
declares it under `effects`. Forge asks the chat's owner, or an organization
admin for everyone, to agree before an agent using it starts. Two kinds
exist: `opens-window` (a window outside Studio) and `browser-profile`
(browser state kept between chats); Forge refuses any other.

```yaml
engines:
  forge: '>=0.11.0'
effects:
- id: opens-window
  summary: Opens a Chrome window on this computer to search the web. It comes to the front when a search engine asks you to prove you're not a robot.
  when: {headless: false}
  where: desktop
- id: browser-profile
  summary: Remembers search-engine sign-ins and cookies in its own browser, separate from yours.
  where: desktop
- id: browser-profile
  summary: Keeps search-engine cookies in a browser on the server that runs this chat, shared with other chats on that server. It holds no sign-in of yours.
  where: hosted
```

- `summary` is one sentence for the user, shown as written; changing it asks
  everyone again.
- `when` lists property values that switch the effect on, all of which must
  match; a property a profile leaves unset takes its `properties_schema`
  default. Without `when`, the effect is always on.
- `where` is `desktop` (Studio's own Forge) or `hosted` (a server); without
  it, both. One id may have a desktop and a hosted wording, never two of
  either. A hosted Forge refuses an effect with only a desktop wording, such
  as a visible browser window.
- An implementation with `effects` sets `engines.forge` to `'>=0.11.0'`, the
  first Forge that reads them; `forge dep pack` refuses it otherwise.

Forge asks about the id's newest version's effects, whatever version a
launch uses. So a change to `effects` needs a new version, and the newest
version must declare every effect any other stored version declares, for
every place (`where`) it applies and under conditions (`when`) no narrower:
Forge refuses storing a version, older or newer, that goes beyond the
newest. `make check-effects BASE=origin/main` (in CI) fails on either,
comparing the newest file with every other version here and at `BASE`, and
on a malformed effect. It checks the apps' agent entries' `effects` against
the app's version: a change needs a new app version, and a newer one may not
drop an effect id.

### Forge floor for apps past an older implementation version

A Forge older than 0.11.0 binds the implementation version the profile
names. When that version's `package` and an agent's lock pin one package at
two versions, the launch fails. Forge 0.11.0 and later choose the stored
version that fits the lock instead. So an app version that pins a package
newer than an older implementation version does needs Forge 0.11.0, and
says so in `rustic-app.yaml`:

```yaml
engines:
  forge: ">=0.11.0"
```

`forge app pack` doesn't raise the floor for this (it raises it only for the
fields it knows), so set it by hand. `make check-floors` (in CI, after
`make pack`) fails when an app version the next release would publish
(`make -s unreleased`) has a pin of this kind and an `engines.forge` that
allows a Forge older than 0.11.0. Concretely, for each app version:

- its pins are every exact (`==`) pin in its `registry.yaml` (`package` and
  `with_dependencies`), and, when `dist/` holds the packed version, every
  pin in its locks;
- an older implementation version is any file in `implementations/` but
  the newest of its id, and its pin is its `package`;
- names are compared normalised (PEP 503) and extras ignored; the check
  fails when the app pins a package at a newer version than any older
  implementation version pins it, and the lowest version `engines.forge`
  allows is below 0.11.0.

Published app versions are left alone, since they can't change, and so are
apps `store/store.yaml` lists as `unlisted` until they are listed. For
example, Scout 6.2.0 pins `rusticai-serpapi==1.6.1` while browser search
1.1.3 pins 1.6.0, so it requires Forge 0.11.0.

## Changing the store site

`store/` is the app store site. The packages it lists come from the
releases; the files here are its settings and look. A change to `store/` or
to `host/trusted-publishers.yaml` reaches the site when the store next
builds: run the store workflow by hand (**Actions**, **store**, **Run
workflow**) once it is merged, or wait for the next release. See
[RELEASING.md](RELEASING.md#the-app-store) for how it is built.

- `store/store.yaml`: the store's name, where its packages come from,
  withdrawn (`yanked`) versions with the reason Studio shows, and
  `unlisted` apps.
- `store/about.md`, `store/index.md`, `store/_config.yml`: the rest of the
  site.

The site is written for people who don't have Rustic Studio yet: what the
apps are for, what each one does and needs, and a button to get Studio. It
uses Studio's colors and Inter type (`rusticLightTheme` in
`@rustic-ai/ui-components`). Its templates replace the store kit's, which
supplies the base styles and a few small includes (`trust-short.html`):

- The pages: the home page (`store/_layouts/home.html`: featured apps,
  categories, recently updated), every app with search (`store/apps.md`,
  `_layouts/apps.html`), the categories (`store/categories.md`, and a page
  per category from `_layouts/category.html`), Getting started
  (`store/start.md`), About, and each app's page (`_layouts/app.html`).
  `store/_plugins/category_pages.rb` makes a category's page from the
  categories `forge store export` lists, so a new category needs no file;
  give it a line under `categories` in `store/_data/storefront.yml` (the
  store tests ask for one).
- `store/_layouts/default.html`, `store/_includes/app-card.html`,
  `app-icon.html` and `category-tiles.html`: the header and footer, an
  app's card and a category's tile. The card matches Studio's App Store
  card (`StoreAppCard` in rustic-ui): change both together. Keep the card's
  `data-app`, `data-category` and `data-text` attributes and the apps
  page's `data-*` hooks: `store/assets/js/search.js` uses them. It
  replaces the kit's search script and keeps a search in the address
  (`/apps/?q=…&category=…`).
- `store/_includes/access.html`, `trust.html`, `software.html` and
  `versions.html`: the sections under Technical details on an app's page,
  copied from the kit and reworded for people who don't run Forge.
  When the kit pin in `store.yml` moves, check its templates' changes
  against every file here that replaces one of the kit's.
- `store/_sass/storefront.scss` and `store/assets/css/store.scss`: the
  layout and look, on top of the kit's styles; `store/_sass/store-variables.scss`
  sets the kit's own colors to Studio's.
- `store/_data/storefront.yml`: the pages' words, each category's line,
  and `studio_url`, where every "Get Rustic Studio" button goes.
- `store/_data/apps.yml`: per app, its "How it works" steps, its place
  in Featured, and `model_need` when it needs more than one AI model. Everything else on an app's page comes from its package's
  `listing`, so it changes only with a release.
- `store/_data/agents.yml`: what each agent class lets an app do, in plain
  words. An app's "What it can do" lists
  these for its agents.
- `store/_data/app_agents.json`: not in git. The store workflow writes it
  from the packages the releases published (`tools/store_agents.py`): the
  agents each app version's blueprint names, for the Agents list on its
  page, under Technical details. To see the list in a local build, run the tool on a folder of
  packages (`dist/` after `make pack`).
- `store/_data/secrets.yml`: each key apps ask for, whether it's optional
  and what it adds. The catalog lists every key as required.

`make store-tests` (run by the check workflow) fails when an app uses an
agent class or key these files don't describe, or when a key's optional
flag differs from the app's `registry.yaml`. Adding an app with a new agent
means adding a line to `agents.yml`.

- `store/assets/store-icon.png`: Rustic's mark from Studio (rustic-ui
  `public/rustic-logo-icon.png`), the store's icon in `store.yaml`.
- `store/_includes/head-custom.html`: loads Inter, as Studio does.
- `store/assets/app-icons/<app id>.svg`: for an app without an icon, the
  avatar Studio draws for it (DiceBear "shapes", seeded with the app id).
  After adding an app, run `make store-icons DICEBEAR=../rustic-ui/node_modules`
  (Node, and DiceBear 9.4.3 as in Studio) and commit the new file.

## Commits and pull requests

- Branch off `main` and open a pull request to `main`. Nobody can push to
  `main` directly.
- Write the commit subject as a short imperative sentence in plain
  English, such as "Keep apps in the repository without publishing them".
  An area prefix is fine when it helps (`ci:`, `store:`). The history does
  not use Conventional Commits.
- Use the body to say why, and list the changes as bullets when there are
  several.
- Keep one change per pull request. Bump the version of every app it
  changes, add a new version file for every implementation it changes, and
  copy changed host files and implementations to rustic-ui in the same
  change.
- Run the checks above before you push.

## Review

`.github/CODEOWNERS` names the maintainers who review every file. Their
review decides what gets signed as a Rustic AI app, so `.github/` and
`host/trusted-publishers.yaml` are listed on their own.

The `main` branch ruleset requires:

- a pull request approved by a code owner after its last push;
- every review thread resolved;
- no force pushes and no deletion of `main`.

Nobody can bypass it.

The check workflow must pass. Workflows from outside contributors' pull
requests wait for a maintainer's approval before they run.

Actions in workflows must be pinned to a full commit SHA, and only GitHub's
own actions and `astral-sh/setup-uv`, `ruby/setup-ruby` and
`rustic-ai/rustic-store-kit` may run. A maintainer has to allow a new action
in the repository settings before a workflow can use it. Dependabot
(`.github/dependabot.yml`) proposes weekly updates to the pins.

## Reporting security issues

Don't open a public issue for a vulnerability. Report it privately through
the repository's **Security** tab, **Report a vulnerability**:
<https://github.com/rustic-ai/rustic-apps/security/advisories/new>.

Report other problems with an app in
[the issues](https://github.com/rustic-ai/rustic-apps/issues).
