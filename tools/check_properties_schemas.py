"""Check every dependency implementation's properties schema.

    python3 tools/check_properties_schemas.py [implementations]

Fails unless every implementation in the folder (default implementations/)
has a properties_schema that is a valid JSON schema (draft 2020-12, the
draft Forge compiles it as) of an object, and every preset's properties
validate against it, as Forge checks a profile's properties when one is
saved. A preset without properties is checked as {}, as Forge does.

Properties never hold credentials, so a schema property named like one
(api_key, secret, password, token) fails too, unless it names the
environment variable a credential is read from (ending in _env) or the
schema marks it `x-rustic-not-credential: true` (a fixed placeholder, such
as the key a keyless local server is sent).

Needs PyYAML and jsonschema.
"""

import re
import sys
from pathlib import Path

import jsonschema
import yaml

ROOT = Path(__file__).resolve().parent.parent
SECRET_NAME = re.compile(r'(^|_)(api_?key|secret|password|token|access_key)s?($|_)', re.IGNORECASE)


def property_names(schema, path=''):
    """Every property name a schema declares, with its path."""
    if isinstance(schema, dict):
        for name, sub in (schema.get('properties') or {}).items():
            yield f'{path}{name}', name, sub
            yield from property_names(sub, f'{path}{name}.')
        for keyword in ('anyOf', 'oneOf', 'allOf'):
            for sub in schema.get(keyword) or []:
                yield from property_names(sub, path)
        if isinstance(schema.get('items'), dict):
            yield from property_names(schema['items'], f'{path}[].')


def check(path):
    problems = []
    impl = yaml.safe_load(path.read_text())
    path = path.resolve()
    path = path.relative_to(ROOT) if path.is_relative_to(ROOT) else path
    schema = impl.get('properties_schema')
    if not isinstance(schema, dict) or not schema:
        return [f'{path}: no properties_schema']
    try:
        jsonschema.Draft202012Validator.check_schema(schema)
    except jsonschema.SchemaError as err:
        return [f'{path}: properties_schema is not a valid JSON schema: {err.message}']
    if schema.get('type') != 'object':
        problems.append(f'{path}: properties_schema must have type: object')
    for where, name, sub in property_names(schema):
        exempt = isinstance(sub, dict) and sub.get('x-rustic-not-credential') is True
        if SECRET_NAME.search(name) and not name.endswith('_env') and not exempt:
            problems.append(f'{path}: properties_schema declares {where}, a credential: '
                            'make it a requirement, not a property')
    validator = jsonschema.Draft202012Validator(schema)
    for index, preset in enumerate(impl.get('presets') or []):
        name = preset.get('id') or impl.get('id')
        for err in validator.iter_errors(preset.get('properties') or {}):
            where = '.'.join(str(p) for p in err.absolute_path) or '(properties)'
            problems.append(f'{path}: preset {name} (presets[{index}]) {where}: {err.message}')
    return problems


def main(argv):
    folder = Path(argv[1]) if len(argv) > 1 else ROOT / 'implementations'
    files = sorted(folder.glob('*.yaml'))
    if not files:
        raise SystemExit(f'no implementations in {folder}')
    problems = [problem for path in files for problem in check(path)]
    for problem in problems:
        print(f'::error::{problem}')
    if problems:
        sys.exit(1)
    print(f'{len(files)} implementations: every preset fits its properties_schema')


if __name__ == '__main__':
    main(sys.argv)
