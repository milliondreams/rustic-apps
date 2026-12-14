# Build and install the Rustic apps in apps/.
#
#   make validate          check every app
#   make pack              write dist/<id>-<version>.rustic for every app,
#                          with locked agent packages, an SBOM, and the needs
#                          and catalog entries read from each agent class
#   make pack-deps         write dist/<id>-<version>.rdep for every dependency
#                          implementation version in implementations/ (needs
#                          Forge 0.10.0 or later, the first with `forge dep`)
#   make prune-dist        remove packages in dist/ a newer version of the same
#                          id supersedes (pack and pack-deps warn about them)
#   make sign KEY=...      sign every packed app and implementation with an
#                          Ed25519 key
#   make sign SIGSTORE=1   sign keylessly with Sigstore (CI, or a browser sign-in)
#   make verify            check that every packed app and implementation is
#                          signed by a trusted publisher (VERIFY_REQUIRE=signed
#                          only checks that the signatures are valid)
#   make sbom              list every packed app's packages
#   make install           install every packed app into a running Forge
#   make check-host        compare host/ and implementations/ with a Rustic
#                          Studio checkout, and check-implementations
#   make check-implementations
#                          fail if an implementation version differs from the
#                          same id and version at BASE (main), or a file in
#                          implementations/ isn't named <id>-<version>.yaml
#   make check-effects     fail if an implementation version's or an app's agent
#                          entry's effects changed without a new version
#                          compared with BASE (main), if an implementation's
#                          newest version doesn't declare every effect another
#                          version does, or if an effect is malformed (needs
#                          PyYAML)
#   make check-properties  fail unless every implementation has a
#                          properties_schema that every preset's properties
#                          fit, and that names no credential (needs PyYAML
#                          and jsonschema)
#   make check-registries  fail if a registry entry installs a package without
#                          an exact (==) pin, or if apps' entries for one class
#                          differ, unless tools/registry-differences.yaml says why
#                          (tools/registry_entries.py pin sets a package in
#                          every app; needs PyYAML)
#   make blueprints        write each packed app's blueprint to
#                          build/blueprints/<app id>.json, with its manifest and
#                          catalog in build/packages/<app id>/, for the tests
#   make route-tests       run the blueprint route tests in tests/ (needs
#                          Python with jsonata, and make pack blueprints)
#   make app-tests         check every packed app's launch fields, routes,
#                          registry entries and dependency choices
#                          (tests/test_app_blueprints.py; needs PyYAML, and
#                          make pack blueprints)
#   make todo-tests        run the Todo flow's contract tests with a scripted
#                          model (tests/todo_react; needs rusticai-core,
#                          rusticai-llm-agent, pytest and PyYAML, and make
#                          pack blueprints)
#   make e2e               install Todo and Multi-LLM from a local store into a
#                          Forge built from FORGE_SRC and configured as Rustic
#                          Studio is (STUDIO_RESOURCES), and run them on a fake
#                          model (tests/e2e; needs uv, Python 3.13 and Go, and
#                          skips without them)
#   make releases          write REPO's releases to build/releases.jsonl
#                          (needs gh, signed in)
#   make unreleased        list the apps whose version no release has
#                          published: what the next release packs
#   make unreleased-deps   the same for dependency implementations
#   make unlisted          list the apps store/store.yaml leaves out, which
#                          releases don't pack
#   make check-versions    fail if an app or implementation changed since a
#                          release published its version, without bumping it,
#                          or a published implementation version is missing
#   make check-floors      fail if an app version the next release publishes
#                          pins a package newer than an older implementation
#                          version does, and its engines.forge allows a Forge
#                          older than 0.11.0, the first that chooses the
#                          implementation version per launch (needs PyYAML)
#   make store-icons       write the icon Studio draws for each app to
#                          store/assets/app-icons (needs Node and DiceBear:
#                          DICEBEAR=../rustic-ui/node_modules)
#
# A release publishes each app version once (see RELEASING.md). To
# pack only the apps the next release would publish:
#   make pack APPS="$(make -s unreleased)"
#
# sign, verify, sbom and install work on the packages already in dist/ and
# fail if there are none (sign and verify take the .rdep files there too, and
# work with only those). They never repack, so a signed package stays
# signed. Signing replaces a package's existing signatures.
#
# Packing locks agent packages, which needs network access (or a warm uv
# cache). PACK_FLAGS=--no-lock packs without locks, for offline builds.
#
# FORGE is the forge binary. REGISTRY is the host's platform registry, which
# an app may use but not replace (the copy of Rustic Studio's in host/); every
# other agent class comes from the app's own registry.yaml. IMPLEMENTATIONS
# is the folder of dependency implementations (every released version of each,
# as <id>-<version>.yaml), whose resolver packages an app may not ship. TRUST
# is the trusted publishers file `make verify` checks against; it defaults to
# the copy of Studio's trusted-publishers.yaml in host/.

FORGE ?= forge
SERVER ?= http://localhost:9090
REGISTRY ?= host/forge-agent-registry.yaml
IMPLEMENTATIONS ?= implementations
PACK_FLAGS ?=
KEY ?=
SIGSTORE ?=
TRUST ?= host/trusted-publishers.yaml
VERIFY_REQUIRE ?= verified
# Studio's forge configuration, for check-host.
STUDIO_CONF ?= ../rustic-ui/electron-resources/rustic-forge-conf
# The git ref check-implementations compares implementations/ with.
BASE ?= main
HOST_FILES := forge-agent-registry.yaml trusted-publishers.yaml
PYTHON ?= python3
# The repository whose releases unreleased and check-versions compare with.
REPO ?= rustic-ai/rustic-apps
RELEASES := build/releases.jsonl
# A node_modules folder with DiceBear, for store-icons; empty uses Node's own lookup.
DICEBEAR ?=
# For e2e: a Forge checkout to build, and Studio's electron-resources folder.
FORGE_SRC ?= ../forge
STUDIO_RESOURCES ?= ../rustic-ui/electron-resources

APPS ?= $(patsubst %/rustic-app.yaml,%,$(wildcard apps/*/rustic-app.yaml))
DEPS ?= $(wildcard $(IMPLEMENTATIONS)/*.yaml)
HOST_FLAGS := $(if $(REGISTRY),--registry "$(REGISTRY)") $(if $(IMPLEMENTATIONS),--implementations "$(IMPLEMENTATIONS)")
SIGN_FLAGS := $(if $(KEY),--key "$(KEY)",$(if $(SIGSTORE),--sigstore))
TRUST_FLAGS := $(if $(TRUST),--trust "$(TRUST)")

# Sets "$@" to the packages in dist/, or fails if there are none.
PACKAGES = set -- dist/*.rustic; test -e "$$1" || { echo "no packages in dist/: run make pack first" >&2; exit 1; }
# Fails unless dist/ holds an app package or a dependency implementation.
ANY_PACKAGES = set -- dist/*.rustic dist/*.rdep; for f in "$$@"; do test -e "$$f" && exit 0; done; echo "no packages in dist/: run make pack or make pack-deps first" >&2; exit 1

.PHONY: validate pack pack-deps prune-dist sign verify sbom install check-host check-implementations check-effects check-properties check-registries blueprints store-tests route-tests app-tests todo-tests e2e releases unreleased unreleased-deps unlisted check-versions check-floors store-icons clean

validate:
	@set -e; for app in $(APPS); do "$(FORGE)" app validate "$$app" $(HOST_FLAGS); done

pack:
	@mkdir -p dist
	@set -e; for app in $(APPS); do "$(FORGE)" app pack "$$app" -o dist $(HOST_FLAGS) $(PACK_FLAGS); done
	@$(PYTHON) tools/dist_versions.py dist

pack-deps:
	@"$(FORGE)" --help 2>&1 | grep -Eq '^[[:space:]]+dep[[:space:]]' || { echo "$(FORGE) has no 'forge dep' command: pack-deps needs Forge 0.10.0 or later" >&2; exit 1; }
	@mkdir -p dist
	@set -e; for dep in $(DEPS); do "$(FORGE)" dep pack "$$dep" -o dist; done
	@$(PYTHON) tools/dist_versions.py dist

prune-dist:
	@$(PYTHON) tools/dist_versions.py dist --remove

sign:
	@test -z "$(KEY)" || test -z "$(SIGSTORE)" || { echo "set KEY or SIGSTORE, not both" >&2; exit 1; }
	@test -n "$(KEY)$(SIGSTORE)" || { echo "set KEY=<file.key> or SIGSTORE=1" >&2; exit 1; }
	@$(ANY_PACKAGES)
	@set -e; for pkg in dist/*.rustic; do test -e "$$pkg" || continue; "$(FORGE)" app sign "$$pkg" $(SIGN_FLAGS) --replace; done
	@set -e; for dep in dist/*.rdep; do test -e "$$dep" || continue; "$(FORGE)" dep sign "$$dep" $(SIGN_FLAGS) --replace; done

verify:
	@$(ANY_PACKAGES)
	@set -e; for pkg in dist/*.rustic; do test -e "$$pkg" || continue; echo "$$pkg"; "$(FORGE)" app verify "$$pkg" --require "$(VERIFY_REQUIRE)" $(TRUST_FLAGS); done
	@set -e; for dep in dist/*.rdep; do test -e "$$dep" || continue; echo "$$dep"; "$(FORGE)" dep verify "$$dep" --require "$(VERIFY_REQUIRE)" $(TRUST_FLAGS); done

sbom:
	@set -e; $(PACKAGES); for pkg in "$$@"; do echo "$$pkg"; "$(FORGE)" app sbom "$$pkg"; done

install:
	@set -e; $(PACKAGES); for pkg in "$$@"; do "$(FORGE)" app install "$$pkg" --server "$(SERVER)"; done

check-host:
	@test -d "$(STUDIO_CONF)" || { echo "$(STUDIO_CONF) not found: set STUDIO_CONF to rustic-ui/electron-resources/rustic-forge-conf" >&2; exit 1; }
	@status=0; for f in $(HOST_FILES); do diff -u "host/$$f" "$(STUDIO_CONF)/$$f" || status=1; done; \
	diff -ru "$(IMPLEMENTATIONS)" "$(STUDIO_CONF)/implementations" || status=1; \
	if [ "$$status" -ne 0 ]; then echo "host/ or $(IMPLEMENTATIONS)/ differs from $(STUDIO_CONF): copy the files over" >&2; fi; \
	$(PYTHON) tools/release_plan.py check-implementations "$(BASE)" || status=1; exit "$$status"

check-implementations:
	@$(PYTHON) tools/release_plan.py check-implementations "$(BASE)"

check-effects:
	@$(PYTHON) tools/check_effects.py "$(BASE)"

check-properties:
	@$(PYTHON) tools/check_properties_schemas.py "$(IMPLEMENTATIONS)"

check-registries:
	@$(PYTHON) tools/registry_entries.py check

blueprints:
	@$(PYTHON) tools/blueprints.py dist build/blueprints

store-tests:
	@$(PYTHON) -m unittest discover -s tests -p 'test_store_*.py'

route-tests:
	@$(PYTHON) -m unittest discover -s tests -p 'test_*_routes.py'

app-tests:
	@$(PYTHON) -m unittest discover -s tests -p 'test_app_*.py'

todo-tests:
	@$(PYTHON) -m pytest -q -p no:cacheprovider tests/todo_react/test_todo_react_flow.py

e2e:
	@FORGE_SRC="$(FORGE_SRC)" STUDIO_RESOURCES="$(STUDIO_RESOURCES)" tests/e2e/run.sh

releases:
	@mkdir -p build
	@gh api --paginate "repos/$(REPO)/releases" \
	  --jq '.[] | {tag: .tag_name, draft: .draft, assets: [.assets[].name]}' > "$(RELEASES).tmp"
	@mv "$(RELEASES).tmp" "$(RELEASES)"

unreleased: releases
	@$(PYTHON) tools/release_plan.py unreleased "$(RELEASES)"

unreleased-deps: releases
	@$(PYTHON) tools/release_plan.py unreleased-deps "$(RELEASES)"

unlisted:
	@$(PYTHON) tools/release_plan.py unlisted

check-versions: releases
	@$(PYTHON) tools/release_plan.py check "$(RELEASES)"

check-floors: releases
	@$(PYTHON) tools/check_forge_floor.py "$(RELEASES)" dist

store-icons:
	@node tools/store_icons.mjs $(DICEBEAR)

clean:
	rm -rf dist build
