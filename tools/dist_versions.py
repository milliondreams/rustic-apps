"""Finds packages in dist/ that an id's newer version supersedes.

  python3 tools/dist_versions.py <dist dir> [--remove]

`make pack` and `make pack-deps` write <id>-<version>.rustic and .rdep files
next to the ones earlier runs left, so dist/ can hold several versions of an
id. sign, verify, sbom and install take every package there, so this warns
about each older one, or with --remove deletes it.

Only the standard library is used.
"""
import os
import re
import sys

NAME = re.compile(r'^(?P<id>.+?)-(?P<version>\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.+-]*)?)\.(?P<ext>rustic|rdep)$')
SEMVER = re.compile(r'^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$')


def version_key(version):
    """A sort key that orders versions as semantic versioning does: numbers
    numerically, and a pre-release before its release."""
    match = SEMVER.match(version)
    if not match:
        return ((-1, -1, -1), 0, ())
    numbers = tuple(int(part) for part in match.group(1, 2, 3))
    pre = match.group(4)
    if pre is None:
        return (numbers, 1, ())
    parts = tuple((0, int(p), '') if p.isdigit() else (1, 0, p) for p in pre.split('.'))
    return (numbers, 0, parts)


def superseded(names):
    """The names an id's highest version supersedes, with that version, as
    [(older name, newest name)]."""
    by_id = {}
    for name in names:
        match = NAME.match(name)
        if match:
            by_id.setdefault((match['id'], match['ext']), []).append((version_key(match['version']), name))
    older = []
    for versions in by_id.values():
        versions.sort()
        newest = versions[-1][1]
        older += [(name, newest) for _, name in versions[:-1]]
    return sorted(older)


def main(argv):
    if len(argv) < 2:
        raise SystemExit(__doc__)
    folder, remove = argv[1], '--remove' in argv[2:]
    if not os.path.isdir(folder):
        return
    for name, newest in superseded(os.listdir(folder)):
        path = os.path.join(folder, name)
        if remove:
            os.remove(path)
            print(f'removed {path}: {newest} is newer')
        else:
            print(f'warning: {path} is an older version of {newest}, and the make targets that '
                  f'work on dist/ take it too (make prune-dist removes it)', file=sys.stderr)


if __name__ == '__main__':
    main(sys.argv)
