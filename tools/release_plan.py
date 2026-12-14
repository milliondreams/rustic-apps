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
      Fails if an app's directory changed since the release that published
      its version, or if an implementation version a release published is
      missing from implementations/ or differs from what it published:
      bump the version instead.
  python3 tools/release_plan.py check-implementations <git ref>
      Fails if an implementation version differs from the same id and
      version at <git ref> (such as main). Studio copies implementations/
      from here, and a host that has one version keeps it, so a change
      needs a new version even before a release publishes it.

implementations/ keeps every released version of each implementation, one
file per version, named <id>-<version>.yaml: Forge chooses, per launch, the
stored version that fits an agent's lock. A change is a new file with a new
version; the files of earlier versions stay as they were published. Each
check fails on a file whose name isn't its id and version, and on two files
with one id and version.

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


def text_id_and_version(text):
    """The top-level id and version of an implementation's text, or None for
    a missing field."""
    found = []
    for key in ('id', 'version'):
        match = re.search(rf'^{key}:[ \t]*["\']?([^"\'\s#]+)', text, re.MULTILINE)
        found.append(match.group(1) if match else None)
    return tuple(found)


def implementation_file(impl_id, version):
    """The file an implementation version is kept in."""
    return f'implementations/{impl_id}-{version}.yaml'


def implementations():
    """(file, id, version) of every dependency implementation version, by
    file. Fails on a file whose name isn't <id>-<version>.yaml, and on two
    files with one id and version."""
    found = []
    seen = {}
    for path in sorted(glob.glob(os.path.join(ROOT, 'implementations', '*.yaml'))):
        rel = os.path.relpath(path, ROOT)
        impl_id, version = id_and_version(path)
        if rel != implementation_file(impl_id, version):
            raise SystemExit(f'{rel}: holds {impl_id} {version}, so name it {implementation_file(impl_id, version)}. '
                             'Each version is its own file: to change an implementation, add a file with a new version.')
        if (impl_id, version) in seen:
            raise SystemExit(f'{rel} and {seen[impl_id, version]} both hold {impl_id} {version}')
        seen[impl_id, version] = rel
        found.append((rel, impl_id, version))
    return found


def implementations_at(ref):
    """(id, version) -> (file, text) of the implementations at a git ref,
    whatever their file names there (one file per id before the folder kept
    every version)."""
    listed = subprocess.run(['git', 'ls-tree', '--name-only', f'{ref}:implementations'],
                            cwd=ROOT, capture_output=True, text=True)
    if listed.returncode != 0:
        if subprocess.run(['git', 'rev-parse', '--verify', '--quiet', f'{ref}^{{commit}}'],
                          cwd=ROOT, stdout=subprocess.DEVNULL).returncode != 0:
            raise SystemExit(f'{ref} is not a commit here: fetch it, or pass another ref')
        return {}
    found = {}
    for name in listed.stdout.split():
        if not name.endswith('.yaml'):
            continue
        path = f'implementations/{name}'
        shown = subprocess.run(['git', 'show', f'{ref}:{path}'], cwd=ROOT, capture_output=True, text=True)
        if shown.returncode != 0:
            raise SystemExit(f'git show {ref}:{path} failed')
        impl_id, version = text_id_and_version(shown.stdout)
        if impl_id and version:
            found[impl_id, version] = (path, shown.stdout)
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


def require_tag(tag):
    if subprocess.run(['git', 'rev-parse', '--verify', '--quiet', f'refs/tags/{tag}'],
                      cwd=ROOT, stdout=subprocess.DEVNULL).returncode != 0:
        raise SystemExit(f'tag {tag} is not fetched: fetch the tags (git fetch --tags) and run again')


def check(releases):
    tags = published(releases)
    failed = False
    for directory, app_id, version in apps():
        name = package_name(app_id, version)
        if name not in tags:
            continue
        tag = tags[name][0]
        require_tag(tag)
        versioned_file = f'{directory}/rustic-app.yaml'
        diff = subprocess.run(['git', 'diff', '--quiet', tag, 'HEAD', '--', directory], cwd=ROOT)
        if diff.returncode == 1:
            print(f'::error file={versioned_file}::{directory} changed since {tag} published '
                  f'{app_id} {version}. A published version must not change: bump version in '
                  f'{versioned_file}.')
            failed = True
        elif diff.returncode != 0:
            raise SystemExit(f'git diff {tag} HEAD -- {directory} failed')
    # Every implementation version a release published stays, as published:
    # Forge may choose any stored version for a launch, and hosts keep them.
    kept = {(impl_id, version): path for path, impl_id, version in implementations()}
    at_tag = {}
    for name, name_tags in sorted(tags.items()):
        if not name.endswith('.rdep'):
            continue
        tag = name_tags[0]
        require_tag(tag)
        if tag not in at_tag:
            at_tag[tag] = implementations_at(tag)
        matches = [(impl_id, version) for impl_id, version in at_tag[tag]
                   if dependency_name(impl_id, version) == name]
        if not matches:
            raise SystemExit(f'{tag} published {name}, but no implementation at {tag} has that id and version')
        impl_id, version = matches[0]
        published_text = at_tag[tag][impl_id, version][1]
        path = kept.get((impl_id, version))
        if path is None:
            print(f'::error::{tag} published {impl_id} {version}, and implementations/ no longer has it: '
                  f'restore {implementation_file(impl_id, version)} from {tag} '
                  f'(git show {tag}:{at_tag[tag][impl_id, version][0]}). Every released version is kept.')
            failed = True
            continue
        with open(os.path.join(ROOT, path)) as f:
            if f.read() != published_text:
                print(f'::error file={path}::{path} differs from what {tag} published as {impl_id} {version}. '
                      'A published version must not change: restore it, and put the change in a new version.')
                failed = True
    if failed:
        sys.exit(1)


def check_implementations(ref):
    failed = False
    before = implementations_at(ref)
    for path, impl_id, version in implementations():
        if (impl_id, version) not in before:
            continue
        old_path, old_text = before[impl_id, version]
        with open(os.path.join(ROOT, path)) as f:
            current = f.read()
        if current != old_text:
            print(f'::error file={path}::{path} differs from {impl_id} {version} at {ref} ({old_path}) but keeps '
                  f'its version: put the change in a new version ({impl_id}-<new version>.yaml), leave this '
                  'file as it was, then copy the new file to Studio.')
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
