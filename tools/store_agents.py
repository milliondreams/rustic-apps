"""Writes the agents of every app version in a folder of packages, for the
store site's app pages (store/_data/app_agents.json): each agent's name and
description, by app id and version. The store's own catalog lists agent
classes but not the agents a blueprint names.

  python3 tools/store_agents.py <packages dir> <out file>

A name the launch form sets, such as "{{council_member_1_name}}", shows its
default from the blueprint's configuration, as Studio's app page does; one
with no default is left out. Only the standard library is used.
"""
import json
import os
import re
import sys
import zipfile

PLACEHOLDER = re.compile(r'\{\{\s*([\w.-]+)\s*\}\}')


def agents(spec):
    configuration = spec.get('configuration') or {}

    def default(match):
        value = configuration.get(match.group(1))
        return value if isinstance(value, str) and value.strip() else match.group(0)

    result = []
    for agent in spec.get('agents') or []:
        name = PLACEHOLDER.sub(default, agent.get('name') or '')
        if not name or '{' in name:
            continue
        entry = {'name': name}
        description = (agent.get('description') or '').strip()
        if description:
            entry['description'] = description
        result.append(entry)
    return sorted(result, key=lambda entry: entry['name'].lower())


def main(packages, out):
    found = {}
    for name in sorted(os.listdir(packages)):
        if not name.endswith('.rustic'):
            continue
        with zipfile.ZipFile(os.path.join(packages, name)) as package:
            manifest = json.loads(package.read('manifest.json'))
            blueprint = json.loads(package.read('blueprint.json'))
        found.setdefault(manifest['id'], {})[manifest['version']] = agents(blueprint.get('spec') or {})
    with open(out, 'w') as f:
        json.dump(found, f, indent=2, ensure_ascii=False, sort_keys=True)
        f.write('\n')
    print(f'wrote the agents of {sum(len(v) for v in found.values())} app versions to {out}')


if __name__ == '__main__':
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
