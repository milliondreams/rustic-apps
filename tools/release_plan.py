"""Works out what a release publishes, and checks that published versions
haven't changed. Apps and dependency implementations follow the same rules.

A release publishes each app version once: every package is signed when it
is published, signatures differ every time, and a store refuses two
different packages with the same id and version. So a release only packs
the apps whose version no earlier release has published, and a published
app can't change unless its version is bumped.

  python3 tools/release_plan.py unreleased <releases>
      Prints the directory of every app whose id and version no release
      has published, one per line, leaving out unlisted apps.
  python3 tools/release_plan.py unreleased-deps <releases>
      Prints the file of every dependency implementation (implementations/)
      whose id and version no release has published, one per line.
  python3 tools/release_plan.py unlisted
      Prints the id of every app the store leaves out (`unlisted` in
      store/store.yaml), one per line. Releases don't pack these.
  python3 tools/release_plan.py check <releases>
      Fails if an app's directory, or an implementation's file, changed
      since the release that published its version: bump its version.
  python3 tools/release_plan.py check-implementations <git ref>
      Fails if an implementation's file differs from the one at <git ref>
      (such as main) but keeps its version. Studio copies implementations/
      from here, and a host that has one version keeps it, so a change
      needs a new version even before a release publishes it.

<releases> lists the repository's releases, one JSON object per line, as
`make releases` writes them:

  {"tag": "v1.0.0", "draft": false, "assets": ["ai.rustic.todo-11.0.0.rustic",
                                                "ai.rustic.litellm-chat-1.0.0.rdep"]}

check compares with git, so the release tags must be fetched. It checks
unlisted apps too, so one that was published can be listed again safely.
Only the standard library is used.
"""
import glob
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STORE = os.path.join(ROOT, 'store', 'store.yaml')
APP_ID = re.compile(r'^[a-z0-9]+(?:[.-][a-z0-9]+)+$')


def id_and_version(path):
    """The top-level id and version of a hand-written YAML file."""
    with open(path) as f:
        text = f.read()
    fields = {}
    for key in ('id', 'version'):
        # Top-level keys only: these files are written by hand, but these
        # two are always plain scalars at the top level.
        match = re.search(rf'^{key}:[ \t]*["\']?([^"\'\s#]+)', text, re.MULTILINE)
        if not match:
            raise SystemExit(f'{os.path.relpath(path, ROOT)}: no top-level {key}')
        fields[key] = match.group(1)
    return fields['id'], fields['version']


def apps():
    """(directory, id, version) of every app, by directory."""
    found = []
    for manifest in sorted(glob.glob(os.path.join(ROOT, 'apps', '*', 'rustic-app.yaml'))):
        app_id, version = id_and_version(manifest)
        found.append((os.path.relpath(os.path.dirname(manifest), ROOT), app_id, version))
    return found


def implementations():
    """(file, id, version) of every dependency implementation, by file."""
    found = []
    for path in sorted(glob.glob(os.path.join(ROOT, 'implementations', '*.yaml'))):
        impl_id, version = id_and_version(path)
        found.append((os.path.relpath(path, ROOT), impl_id, version))
    return found


def unlisted_ids():
    """The app ids under `unlisted` in store/store.yaml.

    Reads only that block: `unlisted:` at the top level, then one
    `  <app id>: <reason>` line per app, as Forge's store export reads it.
    """
    with open(STORE) as f:
        lines = f.read().splitlines()
    ids = set()
    inside = False
    for number, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        if not line[0].isspace():
            key, _, rest = line.partition(':')
            inside = key == 'unlisted'
            rest = rest.split('#', 1)[0].strip()
            if inside and rest not in ('', '{}'):
                raise SystemExit(f'store/store.yaml:{number}: write unlisted as one "<app id>: <reason>" line per app')
            continue
        if inside:
            app_id = line.split(':', 1)[0].strip().strip('"\'')
            if not APP_ID.match(app_id):
                raise SystemExit(f'store/store.yaml:{number}: unlisted key {app_id!r} is not an app id')
            ids.add(app_id)
    return ids


def published(path):
    """Package file name -> tags of the published releases that have it,
    oldest first."""
    tags = {}
    with open(path) as f:
        releases = [json.loads(line) for line in f if line.strip()]
    # The API lists the newest release first.
    for release in reversed(releases):
        if release.get('draft'):
            continue
        for name in release.get('assets', []):
            if name.endswith(('.rustic', '.rdep')):
                tags.setdefault(name, []).append(release['tag'])
    return tags


def package_name(app_id, version):
    return f'{app_id}-{version}.rustic'


def dependency_name(impl_id, version):
    return f'{impl_id}-{version}.rdep'


def unreleased(releases):
    tags = published(releases)
    skip = unlisted_ids()
    for directory, app_id, version in apps():
        if app_id not in skip and package_name(app_id, version) not in tags:
            print(directory)


def unreleased_deps(releases):
    tags = published(releases)
    for path, impl_id, version in implementations():
        if dependency_name(impl_id, version) not in tags:
            print(path)


def unlisted():
    for app_id in sorted(unlisted_ids()):
        print(app_id)


def check(releases):
    tags = published(releases)
    items = [(directory, f'{directory}/rustic-app.yaml', app_id, version, package_name(app_id, version))
             for directory, app_id, version in apps()]
    items += [(path, path, impl_id, version, dependency_name(impl_id, version))
              for path, impl_id, version in implementations()]
    failed = False
    for path, versioned_file, item_id, version, name in items:
        if name not in tags:
            continue
        tag = tags[name][0]
        if subprocess.run(['git', 'rev-parse', '--verify', '--quiet', f'refs/tags/{tag}'],
                          cwd=ROOT, stdout=subprocess.DEVNULL).returncode != 0:
            raise SystemExit(f'tag {tag} is not fetched: fetch the tags (git fetch --tags) and run again')
        diff = subprocess.run(['git', 'diff', '--quiet', tag, 'HEAD', '--', path], cwd=ROOT)
        if diff.returncode == 1:
            print(f'::error file={versioned_file}::{path} changed since {tag} published '
                  f'{item_id} {version}. A published version must not change: bump version in '
                  f'{versioned_file}.')
            failed = True
        elif diff.returncode != 0:
            raise SystemExit(f'git diff {tag} HEAD -- {path} failed')
    if failed:
        sys.exit(1)


def check_implementations(ref):
    failed = False
    for path, impl_id, version in implementations():
        shown = subprocess.run(['git', 'show', f'{ref}:{path}'], cwd=ROOT, capture_output=True, text=True)
        if shown.returncode != 0:
            # New since <ref>, or <ref> is missing; tell the two apart.
            if subprocess.run(['git', 'rev-parse', '--verify', '--quiet', f'{ref}^{{commit}}'],
                              cwd=ROOT, stdout=subprocess.DEVNULL).returncode != 0:
                raise SystemExit(f'{ref} is not a commit here: fetch it, or pass another ref')
            continue
        with open(os.path.join(ROOT, path)) as f:
            current = f.read()
        if current == shown.stdout:
            continue
        match = re.search(r'^version:[ \t]*["\']?([^"\'\s#]+)', shown.stdout, re.MULTILINE)
        if match and match.group(1) == version:
            print(f'::error file={path}::{path} differs from {ref} but keeps version {version}: '
                  f'bump version in {path}, then copy it to Studio.')
            failed = True
    if failed:
        sys.exit(1)


def main(argv):
    if argv[1:] == ['unlisted']:
        return unlisted()
    commands = {'unreleased': unreleased, 'unreleased-deps': unreleased_deps, 'check': check,
                'check-implementations': check_implementations}
    if len(argv) != 3 or argv[1] not in commands:
        raise SystemExit(__doc__)
    commands[argv[1]](argv[2])


if __name__ == '__main__':
    main(sys.argv)
