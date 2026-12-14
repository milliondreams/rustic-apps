"""Checks the effects dependency implementations and apps' agent entries
declare: what a resolver or an agent does outside the chat window, which
Forge asks a chat's owner to agree to before it starts.

  python3 tools/check_effects.py <git ref>

Fails when, compared with <git ref> (such as origin/main):

- an implementation version's effects differ from the same id and version
  at <git ref>, or an app's agent entry's effects changed but the app's
  version didn't. Forge asks about the newest version's declaration, so a
  change needs a new version;
- a newer app version drops an effect id an older one declares.

implementations/ keeps every released version, one file per version, and
Forge may choose an older one for a launch while it asks about the newest.
So the newest version of each implementation must declare every effect any
other version declares, here or at <git ref>: the same id, for every place
(desktop, hosted) the other declares it, under conditions (`when`) no
narrower than the other's. Forge refuses storing a version that goes
beyond the newest stored one, in either order.

It also fails on an effect of a kind Forge doesn't know, without a summary,
with a where other than desktop or hosted, or declared twice for one where,
and on an implementation with effects whose engines.forge doesn't require
Forge 0.11.0, the first that reads them.

Needs PyYAML.
"""
import glob
import os
import re
import subprocess
import sys

import yaml

from dist_versions import version_key

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KINDS = ('opens-window', 'browser-profile')
WHERE = (None, 'desktop', 'hosted')
EFFECTS_FLOOR = (0, 11, 0)


def at_ref(ref, path):
    """The file's text at ref, or None when it didn't exist there."""
    result = subprocess.run(['git', 'show', f'{ref}:{path}'], cwd=ROOT, capture_output=True, text=True)
    return result.stdout if result.returncode == 0 else None


def version_tuple(text):
    match = re.match(r'^(\d+)\.(\d+)\.(\d+)', str(text or ''))
    return tuple(int(part) for part in match.groups()) if match else None


def normalized(effects):
    """Effects in a comparable form."""
    out = []
    for effect in effects or []:
        out.append({key: effect.get(key) for key in ('id', 'summary', 'when', 'where')})
    return sorted(out, key=lambda e: (str(e['id']), str(e['where'])))


def problems_in(effects, where_from):
    problems = []
    seen = set()
    for index, effect in enumerate(effects or []):
        if not isinstance(effect, dict):
            problems.append(f'{where_from}: effects[{index}] is not a mapping')
            continue
        kind = effect.get('id')
        if kind not in KINDS:
            problems.append(f'{where_from}: effects[{index}].id {kind!r} is not a kind Forge knows ({", ".join(KINDS)})')
        if not str(effect.get('summary') or '').strip():
            problems.append(f'{where_from}: effects[{index}].summary is required')
        if effect.get('where') not in WHERE:
            problems.append(f'{where_from}: effects[{index}].where must be desktop or hosted, or left out')
        for name, value in (effect.get('when') or {}).items():
            if isinstance(value, (list, dict)):
                problems.append(f'{where_from}: effects[{index}].when.{name} must be a string, number, boolean or null')
        key = (kind, effect.get('where'))
        if key in seen:
            problems.append(f'{where_from}: effect {kind!r} is declared twice for {effect.get("where") or "everywhere"}')
        seen.add(key)
    return problems


def compare(where_from, effects, version, old_effects, old_version):
    problems = []
    if old_version is None:
        return problems
    if normalized(effects) != normalized(old_effects) and version == old_version:
        problems.append(f'{where_from}: its effects changed but its version ({version}) didn\'t; bump the version')
    newer = version_tuple(version) and version_tuple(old_version) and version_tuple(version) > version_tuple(old_version)
    if newer or version == old_version:
        have = {effect.get('id') for effect in effects or []}
        dropped = sorted({effect.get('id') for effect in old_effects or []} - have)
        if dropped:
            problems.append(f'{where_from}: drops effect {", ".join(map(str, dropped))}, which {old_version} declares; '
                            'Forge refuses a version that leaves out an effect an older one declares')
    return problems


def implementations_at(ref):
    """(id, version) -> document of the implementations at ref, whatever
    their file names there."""
    listed = subprocess.run(['git', 'ls-tree', '--name-only', f'{ref}:implementations'],
                            cwd=ROOT, capture_output=True, text=True)
    found = {}
    if listed.returncode != 0:
        return found
    for name in listed.stdout.split():
        if name.endswith('.yaml'):
            doc = yaml.safe_load(at_ref(ref, f'implementations/{name}') or '') or {}
            found[str(doc.get('id')), str(doc.get('version'))] = doc
    return found


def covers(newest, effect):
    """Whether the newest version's effects include an effect of another
    version, everywhere that one applies and under conditions no narrower."""
    where = effect.get('where')
    when = effect.get('when') or {}
    for place in (('desktop', 'hosted') if where is None else (where,)):
        if not any(
            mine.get('id') == effect.get('id')
            and mine.get('where') in (None, place)
            and all(key in when and when[key] == value for key, value in (mine.get('when') or {}).items())
            for mine in newest
        ):
            return False
    return True


def check_implementations(ref):
    problems = []
    versions = {}
    for path in sorted(glob.glob(os.path.join(ROOT, 'implementations', '*.yaml'))):
        rel = os.path.relpath(path, ROOT)
        with open(path) as f:
            doc = yaml.safe_load(f) or {}
        effects = doc.get('effects') or []
        problems += problems_in(effects, rel)
        if effects:
            floor = version_tuple(str((doc.get('engines') or {}).get('forge', '')).lstrip('>=^~ '))
            if floor is None or floor < EFFECTS_FLOOR:
                problems.append(f'{rel}: declares effects, so engines.forge must require Forge 0.11.0 or later (">=0.11.0")')
        versions.setdefault(str(doc.get('id')), {})[str(doc.get('version'))] = (rel, effects, True)
    for (impl_id, version), old_doc in implementations_at(ref).items():
        old_effects = old_doc.get('effects') or []
        mine = versions.get(impl_id, {}).get(version)
        if mine is None:
            versions.setdefault(impl_id, {})[version] = (f'{impl_id} {version} at {ref}', old_effects, False)
        elif normalized(mine[1]) != normalized(old_effects):
            problems.append(f'{mine[0]}: its effects differ from {impl_id} {version} at {ref}, but its version '
                            'didn\'t change; put the change in a new version')
    for impl_id, by_version in sorted(versions.items()):
        here = [version for version, (_, _, in_tree) in by_version.items() if in_tree]
        if not here:
            continue
        newest = max(here, key=version_key)
        newest_path, newest_effects, _ = by_version[newest]
        for version, (where_from, effects, _) in sorted(by_version.items()):
            if version == newest:
                continue
            missing = sorted({f'{e.get("id")} ({e.get("where") or "everywhere"})' for e in effects if not covers(newest_effects, e)})
            if missing:
                problems.append(f'{newest_path}: the newest version must declare every effect an older one does, '
                                f'as broadly; {where_from} declares {", ".join(missing)}. Forge asks about the newest '
                                'version and refuses one that another goes beyond')
    return problems


def entry_effects(text):
    doc = yaml.safe_load(text or '') or {}
    return {entry.get('class_name'): entry.get('effects') or [] for entry in doc.get('entries') or [] if isinstance(entry, dict)}


def app_version(text):
    """rustic-app.yaml's top-level version. The manifest uses tags (!code)
    PyYAML doesn't know, so the version is read as release_plan.py reads it."""
    match = re.search(r'^version:[ \t]*["\']?([^"\'\s#]+)', text or '', re.MULTILINE)
    return match.group(1) if match else None


def check_apps(ref):
    problems = []
    for manifest in sorted(glob.glob(os.path.join(ROOT, 'apps', '*', 'rustic-app.yaml'))):
        app_dir = os.path.dirname(manifest)
        registry = os.path.join(app_dir, 'registry.yaml')
        if not os.path.exists(registry):
            continue
        rel_registry = os.path.relpath(registry, ROOT)
        rel_manifest = os.path.relpath(manifest, ROOT)
        with open(registry) as f:
            entries = entry_effects(f.read())
        with open(manifest) as f:
            version = app_version(f.read())
        old_registry = at_ref(ref, rel_registry)
        old_manifest = at_ref(ref, rel_manifest)
        old_entries = entry_effects(old_registry) if old_registry is not None else {}
        old_version = app_version(old_manifest) if old_manifest is not None else None
        for class_name, effects in sorted(entries.items(), key=lambda item: str(item[0])):
            where_from = f'{rel_registry} {class_name}'
            problems += problems_in(effects, where_from)
            if class_name in old_entries:
                problems += compare(where_from, effects, version, old_entries[class_name], old_version)
    return problems


def main(argv):
    if len(argv) != 1:
        raise SystemExit(__doc__)
    ref = argv[0]
    if subprocess.run(['git', 'rev-parse', '--verify', '--quiet', ref], cwd=ROOT, capture_output=True).returncode != 0:
        raise SystemExit(f'{ref} is not a git ref here; fetch it first')
    problems = check_implementations(ref) + check_apps(ref)
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
