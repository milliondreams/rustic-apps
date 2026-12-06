"""Keeps the agent entries the apps share in step.

Each app owns the registry entry of every agent class it uses
(apps/<app>/registry.yaml), so a class several apps use, such as LLMAgent,
has a copy in each. These commands keep the copies the same:

  python3 tools/registry_entries.py check
      Fails if an entry installs a package (package or with_dependencies)
      without pinning an exact version (==), or if two apps' entries for one
      class differ, unless tools/registry-differences.yaml lists the class
      and those apps with a reason.

  python3 tools/registry_entries.py pin <requirement> [<app dir>...]
      Sets the package, or the with_dependencies item, of every entry that
      installs that distribution, such as `pin rusticai-llm-agent==1.5.3`, in
      every app or only the ones named. Extras an entry has (rusticai-serpapi[local]) are kept unless
      the requirement names its own. Bump the version of each app it changes.

Needs PyYAML for check (pin edits the files as text, so comments and layout
stay as they are).
"""
import glob
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIFFERENCES = os.path.join(ROOT, 'tools', 'registry-differences.yaml')
REQUIREMENT = re.compile(r'^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*(.*)$')


def registries():
    for path in sorted(glob.glob(os.path.join(ROOT, 'apps', '*', 'registry.yaml'))):
        yield os.path.basename(os.path.dirname(path)), path


def load_yaml(path):
    import yaml
    with open(path) as f:
        return yaml.safe_load(f) or {}


def unpinned(entry):
    """The requirements an entry installs without an exact version."""
    packages = [entry.get('package')] if entry.get('package') else []
    packages += [str(item) for item in entry.get('with_dependencies') or []]
    return [p for p in packages if not parse_requirement(p)[3].startswith('==')]


def check():
    entries = {}
    loose = []
    for app, path in registries():
        for entry in load_yaml(path).get('entries') or []:
            entries.setdefault(entry['class_name'], {})[app] = entry
            loose += [f'apps/{app}/registry.yaml: {entry["class_name"]} installs {p}' for p in unpinned(entry)]
    if loose:
        print('Unpinned packages (pin each to the exact version its app was tested with, '
              'with tools/registry_entries.py pin <name>==<version>):', file=sys.stderr)
        for line in loose:
            print(f'  {line}', file=sys.stderr)
    allowed = {}
    if os.path.exists(DIFFERENCES):
        for item in load_yaml(DIFFERENCES).get('differences') or []:
            if not str(item.get('reason', '')).strip():
                raise SystemExit(f'{DIFFERENCES}: {item.get("class_name")} needs a reason')
            allowed[item['class_name']] = set(item.get('apps') or [])
    failed = False
    for class_name, by_app in sorted(entries.items()):
        variants = {}
        for app, entry in by_app.items():
            variants.setdefault(json.dumps(entry, sort_keys=True), []).append(app)
        if len(variants) < 2:
            continue
        # The apps whose entry differs from the most common one.
        common = max(variants.values(), key=len)
        differing = {app for apps in variants.values() if apps is not common for app in apps}
        if differing <= allowed.get(class_name, set()):
            continue
        failed = True
        print(f'{class_name} differs between apps:', file=sys.stderr)
        for apps in variants.values():
            print(f'  {", ".join(sorted(apps))}: {json.dumps(by_app[apps[0]], sort_keys=True)}', file=sys.stderr)
    if failed:
        print('Make the entries match (tools/registry_entries.py pin <requirement> sets a package '
              'everywhere), or list the class, the differing apps and the reason in '
              'tools/registry-differences.yaml.', file=sys.stderr)
    if failed or loose:
        sys.exit(1)


def parse_requirement(text):
    match = REQUIREMENT.match(text)
    if not match:
        raise SystemExit(f'{text!r} is not a requirement such as rusticai-llm-agent==1.5.3')
    name, extras, spec = match.groups()
    return re.sub(r'[-_.]+', '-', name).lower(), name, extras or '', spec.strip()


def pin(requirement, apps):
    target, name, extras, spec = parse_requirement(requirement)
    if not spec.startswith('=='):
        raise SystemExit(f'{requirement}: pin an exact version (==)')
    changed = []
    for app, path in registries():
        if apps and app not in apps:
            continue
        with open(path) as f:
            lines = f.readlines()
        edited = False
        in_dependencies = False
        for i, line in enumerate(lines):
            if re.match(r'^\s*with_dependencies:\s*$', line):
                in_dependencies = True
                continue
            match = re.match(r'^(\s*package:\s*)(\S.*?)\s*$', line)
            if in_dependencies and not match:
                match = re.match(r'^(\s*-\s+)(\S.*?)\s*$', line)
                if not match:
                    in_dependencies = False
            elif match:
                in_dependencies = False
            if not match:
                continue
            current, _, current_extras, _ = parse_requirement(match.group(2))
            if current != target:
                continue
            new = f'{name}{extras or current_extras}{spec}'
            if new != match.group(2):
                lines[i] = f'{match.group(1)}{new}\n'
                edited = True
        if edited:
            with open(path, 'w') as f:
                f.writelines(lines)
            changed.append(app)
    for app in changed:
        print(f'apps/{app}')
    if not changed:
        print(f'no entry changed: none installs {name} at another version', file=sys.stderr)


def main(argv):
    if argv[1:] == ['check']:
        return check()
    if len(argv) >= 3 and argv[1] == 'pin':
        return pin(argv[2], set(os.path.basename(a.rstrip('/')) for a in argv[3:]))
    raise SystemExit(__doc__)


if __name__ == '__main__':
    main(sys.argv)
