"""Checks that an app version which needs Forge to choose an implementation
version per launch requires a Forge that does.

  python3 tools/check_forge_floor.py <releases> [<dist dir>]

implementations/ keeps every released version of each implementation. Forge
0.11.0 and later bind each agent to the stored version of a profile's
implementation whose package fits the agent's lock; an older Forge binds
the version the profile names, and a launch fails when its package and the
lock pin one package at two versions. So an app that pins a package at a
version newer than an older implementation version pins can launch only on
a Forge that chooses, and its `engines.forge` must require 0.11.0 or later.
`forge app pack` doesn't raise the floor for this, so it is set by hand.

An app's pins are its registry.yaml entries' `package` and
`with_dependencies`, and, when <dist dir> (default dist/) holds the packed
app version, the locks in it. Names are compared normalised (PEP 503) and
extras ignored; only exact (==) pins count. An older implementation version
is any one but the newest of its id.

Only the app versions the next release would publish are checked: those no
release has published (<releases>, as `make releases` writes it), leaving
out the apps store/store.yaml lists as `unlisted`, as `make unreleased`
does. A published version can't change, and an unlisted app is checked once
it is listed.

Needs PyYAML.
"""
import os
import re
import sys
import zipfile

import yaml

from dist_versions import version_key
from release_plan import apps, implementations, package_name, published, unlisted_ids

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# The first Forge that chooses the implementation version per launch.
FLOOR = (0, 11, 0)
PIN = re.compile(r'^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*==\s*([^\s;,\\]+)')
BOUND = re.compile(r'(>=|==|~=|>|\^)\s*v?(\d+(?:\.\d+)*)')


def normalize(name):
    return re.sub(r'[-_.]+', '-', name).lower()


def pin(requirement):
    """(normalised name, version) of an exact pin, or None."""
    match = PIN.match(str(requirement or ''))
    return (normalize(match.group(1)), match.group(2)) if match else None


def pep440_key(version):
    """Orders the release numbers of PEP 440 versions; a pre-release or
    other suffix sorts before its release."""
    match = re.match(r'^v?(\d+(?:\.\d+)*)(.*)$', version)
    if not match:
        return ((), 0, version)
    numbers = tuple(int(part) for part in match.group(1).split('.'))
    numbers += (0,) * (6 - len(numbers))
    suffix = match.group(2)
    return (numbers, 0 if suffix else 1, suffix)


def older_pins():
    """Normalised package name -> [(version, implementation id, its
    version)] pinned by an implementation version that isn't its id's
    newest."""
    by_id = {}
    for path, impl_id, version in implementations():
        with open(os.path.join(ROOT, path)) as f:
            package = (yaml.safe_load(f) or {}).get('package')
        by_id.setdefault(impl_id, []).append((version, package))
    pins = {}
    for impl_id, versions in by_id.items():
        newest = max(versions, key=lambda item: version_key(item[0]))[0]
        for version, package in versions:
            pinned = pin(package)
            if version != newest and pinned:
                pins.setdefault(pinned[0], []).append((pinned[1], impl_id, version))
    return pins


def app_pins(directory, app_id, version, dist):
    """[(normalised name, version, where)] of the app's exact pins."""
    found = []
    registry = os.path.join(ROOT, directory, 'registry.yaml')
    if os.path.exists(registry):
        with open(registry) as f:
            entries = (yaml.safe_load(f) or {}).get('entries') or []
        for entry in entries:
            for requirement in [entry.get('package')] + list(entry.get('with_dependencies') or []):
                pinned = pin(requirement)
                if pinned:
                    found.append((*pinned, f'{directory}/registry.yaml ({entry.get("class_name")})'))
    packed = os.path.join(dist, package_name(app_id, version))
    if os.path.exists(packed):
        with zipfile.ZipFile(packed) as package:
            for name in sorted(package.namelist()):
                if name.startswith('locks/') and name.endswith('.txt'):
                    for line in package.read(name).decode().splitlines():
                        pinned = pin(line)
                        if pinned:
                            found.append((*pinned, f'{os.path.relpath(packed, ROOT)} {name}'))
    return found


def forge_floor(directory):
    """The lowest Forge version the app's engines.forge allows, or None."""
    with open(os.path.join(ROOT, directory, 'rustic-app.yaml')) as f:
        text = f.read()
    # The manifest uses tags (!code) PyYAML doesn't know: read the one field.
    block = re.search(r'^engines:[^\n]*\n((?:[ \t]+[^\n]*\n|[ \t]*\n)*)', text, re.MULTILINE)
    match = block and re.search(r'^[ \t]+forge:[ \t]*["\']?([^"\'\n#]+)', block.group(1), re.MULTILINE)
    if not match:
        return None
    bounds = [pep440_key(m.group(2))[0][:3] for m in BOUND.finditer(match.group(1))]
    return max(bounds) if bounds else None


def main(argv):
    if len(argv) not in (1, 2):
        raise SystemExit(__doc__)
    releases = argv[0]
    dist = argv[1] if len(argv) > 1 else os.path.join(ROOT, 'dist')
    tags = published(releases)
    skip = unlisted_ids()
    older = older_pins()
    floor_text = '.'.join(map(str, FLOOR))
    failed = False
    for directory, app_id, version in apps():
        if app_id in skip or package_name(app_id, version) in tags:
            continue
        reasons = sorted({
            f'{where} pins {name}=={app_version}, newer than {impl_id} {impl_version}\'s {name}=={impl_pin}'
            for name, app_version, where in app_pins(directory, app_id, version, dist)
            for impl_pin, impl_id, impl_version in older.get(name, [])
            if pep440_key(app_version) > pep440_key(impl_pin)
        })
        if not reasons:
            continue
        floor = forge_floor(directory)
        if floor is not None and floor >= FLOOR:
            print(f'{app_id} {version}: requires Forge >={floor_text} ({len(reasons)} newer pins)')
            continue
        failed = True
        print(f'::error file={directory}/rustic-app.yaml::{app_id} {version} pins a package newer than an older '
              f'implementation version does, so only a Forge that chooses the version per launch can run it: '
              f'set engines.forge to ">={floor_text}" in {directory}/rustic-app.yaml. ' + '; '.join(reasons))
    if failed:
        sys.exit(1)


if __name__ == '__main__':
    main(sys.argv[1:])
