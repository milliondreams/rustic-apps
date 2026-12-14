# Releasing

This guide covers how the apps in this repository are released: what a
release is, how the release workflow packs, signs and publishes them, and
how the app store follows. For adding and changing apps, see
[CONTRIBUTING.md](CONTRIBUTING.md).

## What a release is

A release publishes the apps and dependency implementations whose version
no earlier release has published. It packs each app into a `.rustic`
package and each implementation version (`implementations/<id>-<version>.yaml`)
into a `.rdep` package, signs them with Sigstore in CI, attaches them to a GitHub release of
`rustic-ai/rustic-apps`, and rebuilds the app store at
<https://apps.rustic.ai/>, which Rustic Studio reads.

Each app version is published exactly once: packages are signed when they
are published, signatures differ every time, and the app store refuses two
different packages with the same id and version. So:

- To publish a change to an app, bump `version` in its `rustic-app.yaml`
  (see [CONTRIBUTING.md](CONTRIBUTING.md#changing-an-app-and-bumping-its-version)).
- A release packs and signs only the apps with a new version, and leaves
  every other app as its earlier release published it.
- A release with nothing new to publish stops before it creates a tag.
- A release never packs an app listed under `unlisted` in
  `store/store.yaml`.
- On every pull request, the check workflow fails if an app changed since
  a release published its version without a version bump, and its summary
  lists what the next release would publish. `make unreleased` and
  `make check-versions` do the same locally (they need `gh`, signed in).

## Versions and tags

There are two kinds of version:

- **App versions**, `version` in each `rustic-app.yaml`, such as `11.0.0`.
  The package is named `<id>-<version>.rustic`. A release decides what to
  publish by comparing these names with the packages attached to earlier
  releases (`tools/release_plan.py`).
- **The release's version**, which only names the release. Its tag is
  `v<version>`, such as `v1.0.2`. It must look like `1.2.3`.

When you start a release without a version, the workflow takes the highest
`vX.Y.Z` tag and adds one to the patch number, or uses `1.0.0` when there is
no tag yet. A tag that already exists is refused.

The "Release tags: immutable" ruleset stops everyone, admins included, from
moving or deleting a `v*` tag, so a signed tag always names the commit it
was signed from. A tag is never reused, even if its release failed.

## Before you release

- [ ] Every app to publish has a new `version` in its `rustic-app.yaml`,
      and `listing.release_notes` says what changed.
- [ ] Every changed implementation has a new version file in
      `implementations/`, beside the earlier versions' files, which stay;
      `make -s unreleased-deps` lists the ones the release publishes as
      signed `.rdep` packages.
- [ ] Every app version to publish that pins a package newer than an older
      implementation version requires Forge 0.11.0 (`make check-floors`,
      after `make pack`).
- [ ] `host/` and `implementations/` match Studio's files (`make check-host`).
- [ ] The pull requests are merged to `main`, and the check workflow passed
      on each of them. It runs on pull requests only, not after a merge;
      the release validates and packs `main` again.
- [ ] The check workflow's summary, or `make -s unreleased`, lists exactly
      the apps you mean to publish. Apps you don't want published are
      under `unlisted` in `store/store.yaml`.
- [ ] You are a repository admin, and another maintainer is ready to
      approve the `sign` job.
- [ ] If the latest Forge release breaks packing, the `FORGE_VERSION`
      repository variable holds a working version (see
      [Forge in CI](#forge-in-ci)).

Locally:

```bash
git checkout main && git pull
git fetch --tags
make check-versions
make -s unreleased
```

## Before Studio's cutoff release

Rustic Studio's cutoff release refuses schema 1 packages, drops its bundled
blueprints and reads dependencies only from implementations. It must not
ship until the store has the schema 2 version of every app and the signed
implementations (`.rdep`) for every need they have: a Studio released
earlier finds nothing it can install. Do these in order, and confirm each
before starting the next:

1. [ ] **rustic-ai patch release, if one is needed.** Needed when an
       implementation's `package:` or an app's agent package (a `package:`
       in `apps/*/registry.yaml`) pins a rustic-ai version not yet on PyPI.
       Done when every pin is there:

       ```bash
       for pin in $( { sed -n 's/^package: //p' implementations/*.yaml
                       sed -n 's/^ *package: //p' apps/*/registry.yaml; } |
                     sed 's/\[[^]]*\]//' | sort -u); do
         curl -fsSo /dev/null "https://pypi.org/pypi/${pin%%==*}/${pin##*==}/json" && echo "ok $pin" || echo "MISSING $pin"
       done
       ```

       (`make check-registries` has already refused a registry entry
       without an exact pin.)

       and `make pack` locks every app without `--no-lock`.
2. [ ] **Forge 0.10.0, and its TypeScript client.** Forge's release
       workflow publishes `@rustic-ai/api-client` from the same tag. Done
       when both exist:

       ```bash
       gh release view v0.10.0 --repo rustic-ai/forge
       npm view @rustic-ai/api-client@0.10.0 version   # prints 0.10.0
       ```

       and the check workflow on `main` passed with it (its summary names
       the Forge version it used).
3. [ ] **A rustic-apps release with the signed implementations.** Start a
       release (below) once `make -s unreleased` lists every app and
       `make -s unreleased-deps` every implementation. Done when the
       release has a `.rustic` for every app and a `.rdep` for every file
       in `implementations/`, and both commands print nothing:

       ```bash
       gh release view v<version> --repo rustic-ai/rustic-apps --json assets --jq '.assets[].name'
       make -s unreleased; make -s unreleased-deps
       ```
4. [ ] **The store publish.** The release's last job rebuilds the store.
       Done when that store run shows no "Store built without dependency
       implementations" notice, and the store's catalog lists every
       implementation's new version with at least one signer, and each
       app's new version with its needs:

       ```bash
       curl -fsS https://apps.rustic.ai/rustic-store.json |
         jq -r '.dependencies[] | .id as $id | .versions[] | "\($id) \(.version) signers=\(.signed_by // [] | length)"'
       curl -fsS https://apps.rustic.ai/rustic-store.json |
         jq -r '.apps[] | .id as $id | .versions[] | "\($id) \(.version) needs=\(.requires.needs // [] | length)"'
       ```

       A `rustic-store.json` without `dependencies` means the export found
       no `.rdep`: go back to step 3.
5. [ ] **Studio's cutoff release** (rustic-ui), pinned to Forge 0.10.0 and
       API client 0.10.0. In a pull request to rustic-ui, set
       `"@rustic-ai/api-client": "0.10.0"` in `package.json` and run
       `npm install`, which updates `package-lock.json`; copy
       `implementations/` to `electron-resources/rustic-forge-conf/` if
       `make check-host` reports a difference. Then run its
       **electron-release** workflow with `forge_version` `v0.10.0`. Done
       when the lock names the new client and the run's summary says
       `Bundling Forge v0.10.0 (chosen for this run).`:

       ```bash
       npm ls @rustic-ai/api-client   # in rustic-ui: @rustic-ai/api-client@0.10.0
       ```

## Starting a release

1. Bump the version of each app to publish and merge the pull request to
   `main`.
2. Open the Actions tab, pick **release**, and **Run workflow** on `main`,
   with the release's version or empty for the next patch version (1.0.0
   for the first release). The release's version only names the release;
   each app keeps its own version. Leave `tag_run_id` empty.
3. Another maintainer approves the `sign` job of the run at the tag.
4. The same run publishes the packages and then the app store.

The run on `main` lists the apps to publish, checks that an administrator
started it, creates the `v<version>` tag and starts the workflow again at
the tag. Pushing a `v*` tag yourself starts that run directly. Either way,
the packing, signing and publishing happen in the run at the tag.

## The release workflow, job by job

`.github/workflows/release.yml` runs on `workflow_dispatch` (with the inputs
`version` and `tag_run_id`) and on pushes of `v*` tags. It only runs in
`rustic-ai/rustic-apps`: a fork's packages wouldn't be signed by the
identity Studio trusts, so `plan` and `authorize` check the repository, and
every other job needs one of them. One release runs at a time per ref.

Every job gets only the permissions it needs, so the signing identity is
never available while app code or package installers run.

| Job | Runs in | Permissions | What it does |
| --- | --- | --- | --- |
| `plan` | both runs | `contents: read` | Checks versions and lists the apps to publish. |
| `tag` | the run on `main` | `contents: write`, `actions: write` | Checks who started it, creates the tag, starts the run at the tag. |
| `authorize` | the run at the tag | `actions: read` | Checks that an admin started the release. |
| `pack` | the run at the tag | `contents: read` | Checks the tag is on `main`, validates, packs. |
| `sign` | the run at the tag | `id-token: write` | Waits for approval, signs and verifies. |
| `release` | the run at the tag | `contents: write` | Creates the GitHub release. |
| `store` | the run at the tag | `contents: read`, `pages: write`, `id-token: write` | Runs `store.yml`. |

### plan

Checks out the full history with tags, then:

- `make check-versions` fails if a published app or implementation version
  changed without a version bump, or a published implementation version is
  no longer in `implementations/`.
- `make -s unreleased` lists the apps to publish, and
  `make -s unreleased-deps` the implementations. If both lists are empty,
  the job fails with "Nothing to release", before any tag exists.

The lists go to the job summary and to the `pack` job.

### tag

Runs only for `workflow_dispatch` from a branch. It:

1. fails unless the run is on the default branch, `main`;
2. fails unless the person who started it (`github.triggering_actor`) has
   `admin` permission on the repository;
3. picks the version (the `version` input without a leading `v`, or the
   next patch version) and fails if `v<version>` exists;
4. creates the tag on the commit of the run, then starts `release.yml` at
   the tag with `tag_run_id` set to its own run id.

A tag created with the workflow's token doesn't trigger a push event, so
the tag job starts the run at the tag with `workflow_dispatch`, which the
token may do.

### authorize

Runs at a `v*` tag. Anyone with write access can create a `v*` tag, so this
checks who started the release before anything is packed:

- When the run was started by the tag job (`github-actions[bot]`), it reads
  the run named by `tag_run_id` and checks that it is `release.yml`, started
  by `workflow_dispatch` from `main`, on the commit the tag names. The
  person who started that run is the one checked.
- Otherwise, it checks the person who pushed the tag or started the run.

That person must have `admin` permission. The job summary names them.

### pack

Checks out the full history without saved git credentials, then:

1. checks that the tagged commit is on `main`, and fails otherwise;
2. saves `host/trusted-publishers.yaml` as the `trust-store` artifact,
   before anything from the apps runs;
3. installs uv 0.13.12, without restoring caches, and Forge, through
   `.github/actions/forge`;
4. runs `make validate` on every app, then `make pack APPS="<planned>"` and
   `make sbom`, so the log lists each package's locked packages (skipped
   when no app is planned);
5. runs `make pack-deps DEPS="<planned>"` for the planned implementations;
6. saves `dist/*.rustic` and `dist/*.rdep` as the `unsigned-packages`
   artifact.

Packing runs uv, which resolves and downloads packages. That is why this
job can't sign. The `trust-store` and `unsigned-packages` artifacts are kept
for one day.

### sign

Runs in the `release` environment, so it waits for a required reviewer to
approve it. Its only permission is `id-token: write`, the OIDC token
Sigstore signs with, and GitHub only hands it out after approval.

It checks out nothing. It:

1. downloads the Forge archive the `pack` job installed and checks it
   against that job's SHA-256;
2. downloads `unsigned-packages` and `trust-store`;
3. for each app package, runs
   `forge app sign <pkg> --sigstore --replace` and then
   `forge app verify <pkg> --require verified --trust trust/trusted-publishers.yaml`,
   and for each `.rdep`, the same with `forge dep sign` and `forge dep verify`;
4. saves the signed packages as the `signed-packages` artifact.

If any package doesn't verify against the trust store, the job fails and
nothing is published.

### release

Downloads `signed-packages` and runs `gh release create` for the tag with
`--verify-tag`. The release is titled with the tag, and its notes list the
packages it publishes followed by GitHub's generated notes. Releases are
immutable: once published, their packages can't be replaced.

### store

Calls `.github/workflows/store.yml` (see [The app store](#the-app-store)).
It is part of the release run, so a store that fails to build fails the
release, where it shows, and re-running the failed job retries it.

## Signing

### What is signed

A signature covers `manifest.json`, which lists the hash of every other
file in the package. A package whose signature doesn't match its contents
is refused in every mode.

### The identity

Releases are signed keylessly with Sigstore. There is no key to keep. The
certificate names the workflow at the tag:

```
issuer:  https://token.actions.githubusercontent.com
subject: https://github.com/rustic-ai/rustic-apps/.github/workflows/release.yml@refs/tags/*
```

`host/trusted-publishers.yaml`, the copy of the trust store Studio ships,
trusts exactly that identity as **Rustic AI**, for app ids under
`ai.rustic.`, and only for `source_repository`
`https://github.com/rustic-ai/rustic-apps` and `source_ref` `refs/tags/v*`.
Those packages show as "Verified: Rustic AI" in Studio.

Renaming `release.yml` or moving the repository changes the identity, so
the trust store, here and in Studio, has to change with it. The store
workflow's OIDC token names `store.yml`, not `release.yml`, so it can't sign
trusted packages. The trust store has an empty `ed25519` list for a future
Rustic AI release key.

### What is verified

- At signing time, `forge app verify --require verified` checks each package
  against the trust store saved before packing.
- The store build requires every package to be verified against
  `host/trusted-publishers.yaml`; an unverified one fails the build instead
  of being listed.
- Studio checks the signature when someone installs the app.

### What Forge installs

Studio shows who signed a package. What it installs depends on Forge's app
trust mode (`--app-trust-mode` / `FORGE_APP_TRUST_MODE`):

- **warn** (the default): unsigned packages, and packages signed by someone
  Forge doesn't trust, install with a warning in the install review.
- **signed**: only signed packages install, and an update must be signed by
  the same signer as the installed version.
- **trusted**: only packages verified for their app id, by the trust store
  or the publisher's domain, install.

### Signing by hand

Official releases come from CI. To sign packages yourself, for testing
(`make sign` and `make verify` handle the `.rdep` files in `dist/` too, so
run `make pack-deps` beside `make pack` to include them):

`make verify` checks that every package in `dist/` is signed by a publisher
in `TRUST` (by default `host/trusted-publishers.yaml`) and fails otherwise.
`make verify VERIFY_REQUIRE=signed` only checks that the signatures are
valid, for packages signed with your own key or identity, or point `TRUST`
at a trust store that has it. `make sign` replaces any signatures a package
already has. Set `KEY` or `SIGSTORE`, not both.

With an Ed25519 key:

```bash
forge app keygen -o ~/.rustic/rustic-ai        # once; keep the .key file secret
make pack
make sign KEY="$HOME/.rustic/rustic-ai.key"
make verify TRUST=path/to/trusted-publishers.yaml
```

A key only verifies once its public key (the `.pub` file) is in a trust
store or the publisher's `https://<domain>/.well-known/rustic-publisher.json`.

With Sigstore, signing in through the browser:

```bash
make pack
make sign SIGSTORE=1
```

In a terminal, `forge app sign --sigstore` opens a browser to sign in with
GitHub, Google or Microsoft (add `--oidc-provider github` to skip the
choice). Your email address goes into the signing certificate and Sigstore's
public log, where it stays. Studio shows such a package as unverified unless
your identity is in its trust store.

## What gets published

- A GitHub release, `v<version>`, with one signed
  `<id>-<version>.rustic` per app it publishes. Each package holds the
  blueprint, `locks/<agent>.txt` for every agent environment, the CycloneDX
  SBOM `sbom.cdx.json`, and the signature.
- One signed `<id>-<version>.rdep` per dependency implementation it
  publishes: the implementation YAML, its manifest and the signature.
- The app store at <https://apps.rustic.ai/>, rebuilt from `main`'s
  `store/` with every signed package attached to any release. Its
  catalog lists the implementations too, so Studio's store page shows them
  under Dependencies. The store
  links to the release assets rather than copying them
  (`host_packages: false`).

Studio adds the store by default, so new releases show up in its App Store.

## The app store

`store/` is Rustic AI's app store, published with GitHub Pages at
<https://apps.rustic.ai/>. The store workflow
(`.github/workflows/store.yml`) builds it with
[rustic-store-kit](https://github.com/rustic-ai/rustic-store-kit), pinned to
a commit: the kit runs `forge store export`, then Jekyll. Its settings:

- `site: store`, the site folder;
- `forge-version: '0.10.0'`, the first Forge that exports the store's
  dependency implementations (see [Forge in CI](#forge-in-ci));
- `trust: host/trusted-publishers.yaml`, so the pages call the same
  publishers verified that Studio does;
- `require: verified`: every package must be signed by a publisher that file
  lists; one that isn't fails the build rather than being listed.

It runs:

- as the last job of every release;
- by hand, from the Actions tab (**store**, **Run workflow**). A merged
  change to `store/` or `host/trusted-publishers.yaml` doesn't republish the
  store: run it by hand once the change is on `main`.

Before the kit runs, the workflow downloads the `.rdep` assets of every
release into `store/dependencies/` (git-ignored), which
`store.yaml`'s `dependencies:` lists. Unlike apps, these files are copied
into the site. Until a release has published one, the workflow drops the
`dependencies:` list (the export refuses a pattern that matches no file)
and says so in a "Store built without dependency implementations" notice
on the run and in its summary: Studio's cutoff release must not ship from
such a store (see
[Before Studio's cutoff release](#before-studios-cutoff-release)).

It always builds `main`'s `store/`, whichever ref it runs for, since
`store.yaml` and the withdrawn versions are edited there. Its `build` job
only runs in `rustic-ai/rustic-apps`. The `deploy` job deploys to the
`github-pages` environment, one deployment at a time.

For the files that make up the site, see
[CONTRIBUTING.md](CONTRIBUTING.md#changing-the-store-site).

## Withdrawing a version

To withdraw a version, add it under `yanked` in `store/store.yaml` with the
reason, and merge the pull request:

```yaml
yanked:
  ai.rustic.todo@1.2.0: Loses tasks on restart; use 1.2.1.
```

Then run the store workflow by hand (see [The app store](#the-app-store)). The version stays in the store, marked
withdrawn, and Studio tells people running it why. The package stays in
its release, since releases are immutable. To replace it, bump the app's
version and release again.

To stop publishing an app altogether, list it under `unlisted` instead (see
[CONTRIBUTING.md](CONTRIBUTING.md#keeping-an-app-unpublished)). The store
then leaves out every version of it.

## Approvals, environments, secrets and settings

The release uses no repository secrets. It signs with the workflow's OIDC
token and uses `github.token` for the GitHub API. The only repository
variable it reads is `FORGE_VERSION`.

Anyone with write access can create a `v*` tag, and the workflow file that
runs is the one at the tagged commit, so the checks below decide what gets
signed. The repository is set up so that only reviewed code on `main` is
signed, and only when an admin starts the release and a maintainer
approves it:

- **Who released.** The `tag` and `authorize` jobs stop unless the person
  who started the release (who pushed the tag, or ran the workflow from the
  Actions tab) is a repository admin.
- **Tags.** "Release tags: immutable" stops everyone, admins included, from
  moving or deleting a `v*` tag. The `pack` job refuses a tag that isn't on
  `main`. There is no rule limiting who can create tags, because the
  release workflow creates them with its own token, which GitHub doesn't
  allow as a ruleset bypass.
- **Protected environment.** The `release` environment needs approval from
  one of the maintainers, admins can't bypass it, and it only runs for `v*`
  tags. The sign job can't get an OIDC token until a reviewer approves it.
  The environment also has "Prevent self-review" on. When the tag job
  started the run at the tag, GitHub records that run as started by
  `github-actions[bot]`, so the rule may not stop the admin who started
  the release from approving it: by convention, another maintainer
  approves.
- **`main`.** The "main" branch ruleset requires a pull request approved by
  a code owner (`.github/CODEOWNERS`) after its last push, with every
  review thread resolved, and blocks force pushes and deletion. Nobody can
  bypass it.
- **Actions.** Workflows get a read-only token unless a job asks for more,
  and can't approve pull requests. Only GitHub's own actions and
  `astral-sh/setup-uv`, `ruby/setup-ruby` and `rustic-ai/rustic-store-kit`
  may run, pinned to a full commit SHA: allow a new action in Settings,
  Actions before using it. Dependabot (`.github/dependabot.yml`) proposes
  updates to the pins. Workflows from outside contributors' pull requests
  wait for a maintainer's approval.
- **Releases** are immutable: once published, their packages can't be
  replaced.
- **Pages.** Source **GitHub Actions**, custom domain `apps.rustic.ai` with
  **Enforce HTTPS** on. The `github-pages` environment allows the `main`
  branch and `v*` tags, since the release run at the tag deploys it. The
  domain needs a CNAME record from `apps.rustic.ai` to
  `rustic-ai.github.io`. The old address,
  `rustic-ai.github.io/rustic-apps/`, redirects to it, but Forge only
  follows catalog redirects that stay on the same host, so Studio uses
  `https://apps.rustic.ai/` directly.

## Forge in CI

The check and release workflows install Forge with
`.github/actions/forge`: the latest Forge release, so a new Forge needs no
change here. Each download is checked against that release's
`checksums.txt` and its build provenance attestation, which proves Forge's
release workflow built it (`gh attestation verify`; 0.9.0 predates
attestations and gets a warning instead). Releases older than 0.10.0, the
first that packs schema 2 apps and has `forge dep` (`make pack-deps`,
signing and verifying `.rdep` packages), are refused.
A release run picks the version once, in the pack job, and the sign job
installs the same archive, checked by its SHA-256. The job summary names
the version used.

To hold Forge at a version, for example while a new release breaks packing,
set the repository variable `FORGE_VERSION` (Settings, Secrets and
variables, Actions, Variables) to it, such as `0.10.0` (nothing older
than 0.10.0 packs schema 2 apps). Delete the variable
to go back to the latest release.

The store workflow doesn't use this action: rustic-store-kit installs its
own Forge, and `FORGE_VERSION` doesn't apply to it. `store.yml` pins it with
the kit's `forge-version` input to 0.10.0, the first release that reads
store.yaml's `dependencies` list and exports `.rdep` packages; raise the
pin there when the store needs a newer Forge. Until a release has published
a dependency implementation, the workflow drops the `dependencies` list from
its copy of store.yaml before the export, which refuses a pattern that
matches no file.

## Verifying a release

Check the run: every job is green, and the `plan` summary lists the apps
you expected. Then check the packages themselves:

```bash
make clean
gh release download v1.0.0 --repo rustic-ai/rustic-apps --pattern '*.rustic' --dir dist
make verify          # signed by a publisher in host/trusted-publishers.yaml
make sbom            # the locked packages of each
forge app inspect dist/ai.rustic.todo-11.0.0.rustic
forge app sbom dist/ai.rustic.todo-11.0.0.rustic --check   # known vulnerabilities (OSV)
```

Replace the tag and package names with the ones you released. Then:

```bash
make -s unreleased   # should no longer list the apps just published
```

Finally, open <https://apps.rustic.ai/> and check that the new versions are
listed, or look for them in Studio's App Store.

## Troubleshooting

**"Nothing to release: every app's version is already published."** The
`plan` job found no app with a new version. Bump the version of each app to
publish and merge it first. No tag was created.

**"... changed since vX published ... bump version in ..."** An app changed
after a release published its version. Bump its version.

**"tag vX is not fetched".** `make check-versions` needs the release tags
locally. Run `git fetch --tags`.

**"Run the release from main".** Start the workflow on `main`, not another
branch.

**"Only repository administrators can release".** The person who started
the release, pushed the tag, or re-ran the run is not an admin. Ask an
admin to start it.

**"vX already exists".** Pick another version, or leave the version empty
for the next patch version. Tags can't be moved or deleted, so a tag from a
failed release is never reused.

**"... is not on main".** The tag points at a commit that isn't on `main`.
Release from `main`.

**The sign job is waiting.** It needs a reviewer of the `release`
environment to approve it: one of the maintainers, other than the one who
started the release.

**Forge fails to install or pack.** The latest Forge release may be broken
or older than 0.10.0. Set `FORGE_VERSION` to a working version and re-run.

**The `sign` job ran more than a day after `pack`.** The `unsigned-packages`
and `trust-store` artifacts are kept for one day. Re-run all jobs of the run
at the tag. `authorize` then checks the person who re-ran it.

**The store job failed.** The release is already published. Fix the cause,
then re-run the failed `store` job, or run the **store** workflow by hand.
A package that doesn't verify against `host/trusted-publishers.yaml` fails
the build.

**A tag exists but has no release.** A run at that tag failed before the
`release` job. Its apps are still unpublished, so the next release picks
them up under a new tag.
