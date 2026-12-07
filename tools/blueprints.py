"""Writes each packed app's resolved blueprint to build/blueprints/<app id>.json,
for the tests in tests/, and beside it, in build/packages/<app id>/, the
package's manifest.json and agents.json (the catalog entries pack read from
the agent classes, with their needs). When the folder holds several versions
of an app, the highest by semantic version is used.

  python3 tools/blueprints.py <packages dir> <out dir>

Only the standard library is used.
"""
import json
import os
import sys
import zipfile

from dist_versions import version_key


def main(packages, out):
    os.makedirs(out, exist_ok=True)
    names = sorted(n for n in os.listdir(packages) if n.endswith('.rustic'))
    if not names:
        raise SystemExit(f'no packages in {packages}: run make pack first')
    newest = {}
    for name in names:
        with zipfile.ZipFile(os.path.join(packages, name)) as package:
            manifest = json.loads(package.read('manifest.json'))
        current = newest.get(manifest['id'])
        if current is None or version_key(manifest['version']) > version_key(current[1]):
            newest[manifest['id']] = (name, manifest['version'])
    for app_id, (name, version) in sorted(newest.items()):
        skipped = [n for n in names if n != name and n.startswith(app_id + '-')]
        if skipped:
            print(f'{app_id}: using {name}, the highest version, not {", ".join(skipped)}')
        with zipfile.ZipFile(os.path.join(packages, name)) as package:
            manifest = json.loads(package.read('manifest.json'))
            blueprint = json.loads(package.read('blueprint.json'))
            catalog = json.loads(package.read('agents.json')) if 'agents.json' in package.namelist() else {}
        path = os.path.join(out, f"{manifest['id']}.json")
        write(path, blueprint)
        extra = os.path.join(os.path.dirname(os.path.normpath(out)), 'packages', manifest['id'])
        os.makedirs(extra, exist_ok=True)
        write(os.path.join(extra, 'manifest.json'), manifest)
        write(os.path.join(extra, 'agents.json'), catalog)
        print(f'wrote {path} and {extra}/ from {name}')


def write(path, document):
    with open(path, 'w') as f:
        json.dump(document, f, indent=2, ensure_ascii=False)
        f.write('\n')


if __name__ == '__main__':
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
