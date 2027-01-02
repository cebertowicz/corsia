#!/usr/bin/env python3
"""Regenerate THIRD-PARTY-NOTICES.md from an installed app bundle.

One command, given an app's `Contents` folder and the repository root:

    python3 scripts/third_party_notices.py \
        --app-contents /path/to/CORSIA-x.y.z.app/Contents \
        --repo /path/to/corsia \
        --out THIRD-PARTY-NOTICES.md

Inputs the command needs:

- Python 3.11 or newer (the script uses tomllib).
- The installed app's `Contents` folder, from a build of this repository.
  These trees must exist and each hold at least one Python distribution:
  Resources/python314t/backend-packages, Resources/python/omlx-packages
  and Resources/python/classifier-packages. Every `*.dist-info`
  distribution anywhere under Contents/Resources is collected.
  Resources/licenses must hold a folder for each tool in BUNDLED_TOOLS,
  with its licence text and its SOURCE file. ripgrep, which the build
  compiles, also has the Cargo.lock that names the crates inside it.
- `frontend/node_modules` installed with `npm ci` inside `frontend/`,
  matching the committed `frontend/package-lock.json`; an installed
  version that differs from the lock stops the run.
- `desktop/src-tauri/Cargo.lock`, and the crate sources of that lock and
  of ripgrep's unpacked under `~/.cargo/registry/src` (the usual Cargo
  registry cache). For any crate missing there, download the exact locked
  version from https://static.crates.io/crates/<name>/<name>-<version>.crate,
  check it against the `checksum` in its `Cargo.lock`, and unpack it into
  the registry source folder before running again.

A Cargo lockfile is deliberately an overinclusive substitute for a
normal-dependency graph: it includes build and platform-specific
dependencies. The script stops with a clear message when any input is
missing and never writes a file with a section left out.
"""
import argparse
import collections
import email.parser
import json
import pathlib
import re
import sys
import tomllib

LICENSE_FILE = re.compile(r'^(licen[sc]e|copying|notice)(?:$|[._-])', re.I)
ALIASES = {'Apache 2.0': 'Apache-2.0', 'Apache License 2.0': 'Apache-2.0',
           'BSD': 'BSD-variant-unspecified', 'LGPLv3': 'LGPL-3.0',
           'MIT License': 'MIT', 'GNU General Public License v3': 'GPL-3.0'}
CLASSIFIERS = {'MIT License': 'MIT', 'Apache Software License': 'Apache-2.0',
               'BSD License': 'BSD-variant-unspecified',
               'Mozilla Public License 2.0 (MPL 2.0)': 'MPL-2.0',
               'Python Software Foundation License': 'PSF-2.0',
               'ISC License (ISCL)': 'ISC'}
# Trees that must exist and hold at least one distribution; a scan of
# everything under Resources alone would silently leave a section out if a
# whole tree were missing.
REQUIRED_PYTHON_TREES = ('python314t/backend-packages', 'python/omlx-packages',
                         'python/classifier-packages')
# Each tool the app bundles, with its licence and the file that holds its text.
BUNDLED_TOOLS = {'agent-browser': ('Apache-2.0', 'LICENSE'), 'git': ('GPL-2.0-only', 'COPYING'),
                 'gws': ('Apache-2.0', 'LICENSE'), 'ripgrep': ('Unlicense OR MIT', 'LICENSE-MIT'),
                 'safehouse': ('Apache-2.0', 'LICENSE')}


def valid_expression(value):
    tokens = re.findall(r'[A-Za-z0-9.+-]+|[()]', value)
    if ''.join(tokens) != re.sub(r'\s+', '', value):
        return False
    operand, depth = True, 0
    for token in tokens:
        if token == '(' and operand:
            depth += 1
        elif token == ')' and not operand and depth:
            depth -= 1
        elif token in ('AND', 'OR', 'WITH') and not operand:
            operand = True
        elif re.fullmatch(r'[A-Za-z0-9.+-]+', token) and token not in ('AND', 'OR', 'WITH') and operand:
            operand = False
        else:
            return False
    return bool(tokens) and not operand and depth == 0


def declaration(value, classifiers=()):
    value = ' '.join((value or '').split())
    if value in ALIASES:
        return ALIASES[value]
    # Older Cargo metadata commonly uses '/' as an alternative separator.
    value = re.sub(r'\s*/\s*', ' OR ', value)
    if value and len(value) < 180 and valid_expression(value):
        return value
    found = [CLASSIFIERS[x] for x in classifiers if x in CLASSIFIERS]
    if found:
        return ' OR '.join(sorted(set(found)))
    return 'unspecified (see metadata)'


def license_files(directory, recursive=False):
    if not directory.is_dir():
        return []
    paths = directory.rglob('*') if recursive else directory.iterdir()
    return sorted((p for p in paths if p.is_file() and LICENSE_FILE.match(p.name)),
                  key=lambda p: str(p).lower())


def license_dir_files(directory):
    if not directory.is_dir():
        return []
    return sorted((p for p in directory.rglob('*') if p.is_file()), key=lambda p: str(p).lower())


def text(path):
    return path.read_text(encoding='utf-8', errors='replace').replace('\r\n', '\n')


def resolve_from_text(licence, files):
    """Resolve only undeclared licence identifiers from the opening licence text."""
    if licence == 'PSFL':
        for path, body in files:
            if re.search(r'python software foundation license version 2', body, re.I):
                return 'PSF-2.0', path
        return licence, None
    if 'BSD-variant-unspecified' not in licence and licence not in {'UNKNOWN', 'unspecified (see metadata)'}:
        return licence, None
    candidates = [(path, body[:5000]) for path, body in files
                  if not pathlib.PurePosixPath(path).name.lower().startswith('notice')]
    for path, body in candidates:
        if re.search(r'redistributions of source code', body, re.I):
            if re.search(r'neither\s+the\s+name', body, re.I):
                return licence.replace('BSD-variant-unspecified', 'BSD-3-Clause') if 'BSD-variant-unspecified' in licence else 'BSD-3-Clause', path
            if re.search(r'redistributions?\s+(?:in\s+)?binary\s+form', body, re.I):
                return licence.replace('BSD-variant-unspecified', 'BSD-2-Clause') if 'BSD-variant-unspecified' in licence else 'BSD-2-Clause', path
        if 'BSD-variant-unspecified' not in licence:
            if re.search(r'permission is hereby granted, free of charge', body, re.I):
                return 'MIT', path
            if re.search(r'apache license\s+version 2\.0', body, re.I):
                return 'Apache-2.0', path
    return licence, None


def entry(ecosystem, name, version, licence, source, files):
    return {'ecosystem': ecosystem, 'name': name, 'version': version,
            'licence': licence, 'source': source, 'files': files}


def python_packages(contents):
    resources = contents / 'Resources'
    for tree in REQUIRED_PYTHON_TREES:
        root = resources / tree
        if not root.is_dir():
            raise FileNotFoundError('Missing bundle input: Resources/' + tree)
        if not any(root.rglob('*.dist-info/METADATA')):
            raise FileNotFoundError('Missing bundle input: Resources/' + tree
                                    + '; no Python distributions found in it')
    results = []
    # Every distribution under Resources, whatever tree it sits in.
    for metadata in sorted(resources.rglob('*.dist-info/METADATA')):
        message = email.parser.Parser().parsestr(text(metadata), headersonly=True)
        classifiers = [v.rsplit('::', 1)[-1].strip() for v in message.get_all('Classifier', [])
                       if v.startswith('License ::')]
        licence = declaration(message.get('License-Expression') or message.get('License'), classifiers)
        source = str(metadata.relative_to(contents))
        files = [(str(p.relative_to(contents)), text(p)) for p in license_files(metadata.parent, True)]
        candidates = list(files)
        # PEP 639: every file under .dist-info/licenses/ is a licence file, whatever its name.
        # Shipped as text only; never used to infer a declaration.
        known = {path for path, _ in files}
        files += [(str(p.relative_to(contents)), text(p)) for p in license_dir_files(metadata.parent / 'licenses')
                  if str(p.relative_to(contents)) not in known]
        if licence == 'BSD-variant-unspecified':
            # Some packages name the BSD variant only in their long description.
            description = text(metadata).partition('\n\n')[2]
            variant = re.search(r'\b([23])-Clause BSD\b|\bBSD-([23])-Clause\b', description)
            if variant:
                licence = 'BSD-' + (variant.group(1) or variant.group(2)) + '-Clause'
                source += '; variant named in METADATA description'
        if licence in {'BSD-variant-unspecified', 'UNKNOWN', 'unspecified (see metadata)'}:
            top_level = metadata.parent / 'top_level.txt'
            names = text(top_level).splitlines() if top_level.is_file() else [message.get('Name', '').replace('-', '_')]
            for name in names:
                if not re.fullmatch(r'[A-Za-z0-9_]+', name):
                    continue
                # The distribution's own folder sits beside its dist-info.
                package_dir = metadata.parent.parent / name
                if not package_dir.is_dir():
                    continue
                for path in sorted(package_dir.iterdir()):
                    if path.is_file() and (LICENSE_FILE.match(path.name) or path.name.lower().startswith('readme')):
                        item = (str(path.relative_to(contents)), text(path))
                        candidates.append(item)
                        if LICENSE_FILE.match(path.name):
                            files.append(item)
        licence, evidence = resolve_from_text(licence, candidates)
        if evidence:
            source += '; licence text: ' + evidence
        elif licence in {'BSD-variant-unspecified', 'UNKNOWN', 'unspecified (see metadata)'}:
            source += '; no single licence identified from metadata or licence text'
            raw = ' '.join((message.get('License') or '').split())
            if raw and len(raw) < 180:
                source += '; metadata licence: ' + raw
            urls = message.get_all('Project-URL', [])
            if urls:
                source += '; ' + urls[0]
        results.append(entry('Python', message.get('Name', metadata.parent.name),
                             message.get('Version', 'unknown'), licence, source, files))
    # The same distribution may be installed in multiple isolated Python trees.
    merged = {}
    for item in results:
        key = (re.sub(r'[-_.]+', '-', item['name']).lower(), item['version'])
        if key not in merged:
            merged[key] = item
            continue
        previous = merged[key]
        previous['source'] += '; ' + item['source']
        if previous['licence'] != item['licence']:
            previous['source'] += '; conflicting declarations: ' + previous['licence'] + ' / ' + item['licence']
            previous['licence'] = 'unspecified (see metadata)'
        seen = {body for _, body in previous['files']}
        previous['files'].extend((path, body) for path, body in item['files'] if body not in seen)
    return list(merged.values())


def npm_packages(repo):
    root = repo / 'frontend'
    if not (root / 'package-lock.json').is_file():
        raise FileNotFoundError('Missing input: frontend/package-lock.json')
    if not (root / 'node_modules').is_dir():
        raise FileNotFoundError('Missing input: frontend/node_modules; run npm ci in frontend/')
    lock = json.loads(text(root / 'package-lock.json'))
    results = []
    for path, data in sorted(lock['packages'].items()):
        if not path or data.get('dev'):
            continue
        directory = root / path
        manifest = directory / 'package.json'
        if not manifest.exists():
            if data.get('optional'):
                continue  # optional packages for other operating systems are not installed
            raise FileNotFoundError('Missing production npm package: frontend/' + path
                                    + '; run npm ci in frontend/')
        package = json.loads(text(manifest))
        if package.get('version') != data.get('version'):
            # The entry's version comes from the lock and its text from the installed package.
            raise FileNotFoundError(f"frontend/{path} is installed at {package.get('version')} but locked at "
                                    f"{data.get('version')}; run npm ci in frontend/")
        licence = data.get('license') or package.get('license') or ''
        if isinstance(licence, dict):
            licence = licence.get('type', '')
        files = [(str(p.relative_to(repo)), text(p)) for p in license_files(directory)]
        licence = declaration(licence)
        candidates = list(files)
        if licence in {'BSD-variant-unspecified', 'UNKNOWN', 'unspecified (see metadata)'}:
            for readme in sorted(directory.glob('[Rr][Ee][Aa][Dd][Mm][Ee]*')):
                if readme.is_file():
                    candidates.append((str(readme.relative_to(repo)), text(readme)))
        licence, evidence = resolve_from_text(licence, candidates)
        source = 'frontend/package-lock.json: ' + path
        if evidence:
            source += '; licence text: ' + evidence
        elif licence in {'BSD-variant-unspecified', 'UNKNOWN', 'unspecified (see metadata)'}:
            source += '; checked installed package licence files and README; no identifiable text found'
        results.append(entry('npm', package.get('name', path.rsplit('node_modules/', 1)[-1]),
                             data.get('version', 'unknown'), licence, source, files))
    return results


def rust_packages(contents, repo):
    locks = {}  # each registry crate's name and version, with the locks that name it
    for kind, root, lock_name in (('input', repo, 'desktop/src-tauri/Cargo.lock'),
                                  ('bundle input', contents, 'Resources/licenses/ripgrep/Cargo.lock')):
        if not (root / lock_name).is_file():
            raise FileNotFoundError(f'Missing {kind}: {lock_name}')
        for package in tomllib.loads(text(root / lock_name))['package']:
            if package.get('source', '').startswith('registry+'):
                locks.setdefault((package['name'], package['version']), []).append(lock_name)
    registry = pathlib.Path.home() / '.cargo/registry/src'
    results = []
    missing = []
    for (name, version), lock_names in locks.items():
        sources = sorted(registry.glob('*/' + name + '-' + version))
        source = sources[0] if sources else None
        if source is None:
            missing.append(name + '-' + version)
            continue
        manifest = source / 'Cargo.toml'
        metadata = tomllib.loads(text(manifest)).get('package', {}) if manifest.is_file() else {}
        licence = declaration(metadata.get('license', ''))
        paths = license_files(source)
        explicit = metadata.get('license-file')
        if explicit and (source / explicit).is_file() and source / explicit not in paths:
            paths.append(source / explicit)
        files = [('Cargo registry: ' + name + '-' + version + '/' + str(p.relative_to(source)), text(p))
                 for p in sorted(paths)]
        results.append(entry('Rust', name, version, licence,
                             '; '.join([*lock_names, 'Cargo registry Cargo.toml']), files))
    if missing:
        raise FileNotFoundError(
            'Missing Cargo crate sources for: ' + ', '.join(sorted(missing))
            + '. Download each exact version from https://static.crates.io/crates/<name>/<name>-<version>.crate,'
              ' check it against the checksum in the Cargo.lock that names it, and unpack it under'
              ' ~/.cargo/registry/src before running again.')
    return results


def tools(contents):
    root = contents / 'Resources/licenses'
    if not root.is_dir():
        raise FileNotFoundError('Missing bundle input: Resources/licenses')
    result = []
    # A tool added to the bundle but not to BUNDLED_TOOLS is still listed.
    for name in sorted({p.name for p in root.iterdir() if p.is_dir()} | set(BUNDLED_TOOLS)):
        directory = root / name
        licence, licence_file = BUNDLED_TOOLS.get(name, ('unspecified (see licence text)', 'LICENSE'))
        for required in (licence_file, 'SOURCE'):
            if not (directory / required).is_file():
                raise FileNotFoundError(f'Missing bundle input: Resources/licenses/{name}/{required}')
        source_text = text(directory / 'SOURCE')
        version_match = re.search(r'\b(?:version\s+)?(\d+\.\d+\.\d+(?:[-.][\w.]+)?)\b', source_text, re.I)
        version = version_match.group(1) if version_match else 'unknown'
        files = [(str(p.relative_to(contents)), text(p)) for p in license_files(directory)]
        result.append(entry('bundled tool', name, version, licence,
                            str((directory / licence_file).relative_to(contents)), files))
    return result


def identifiers(expression):
    if expression.startswith('unspecified') or expression == 'BSD-variant-unspecified':
        return [expression]
    return [part for part in re.findall(r'[A-Za-z0-9.+-]+(?:\s+WITH\s+[A-Za-z0-9.+-]+)?', expression)
            if part not in {'AND', 'OR'}]


def render(entries):
    """Return the shipped notices for the collected entries."""
    entries.sort(key=lambda e: (e['ecosystem'].casefold(), e['name'].casefold(), e['version'], e['source']))
    by_ecosystem = collections.Counter(e['ecosystem'] for e in entries)
    counts = collections.Counter()
    for e in entries:
        for licence in set(identifiers(e['licence'])):
            counts[licence] += 1
    lines = ['# Third-party notices', '',
             'Generated from the installed application bundle, the frontend lock and installed dependencies, and the desktop and ripgrep Cargo locks and local registry sources.',
             'Rust lists every registry crate in the desktop and ripgrep Cargo locks, so it may include build-only or platform-specific crates.',
             'npm lists installed production lock entries, excluding optional packages for other platforms. A lock entry does not prove its code appears in the final web bundle.',
             'Declarations are transcribed from package metadata where available; unspecified or non-SPDX declarations require review.', '',
             '## Package counts', '']
    lines += [f'- {name}: {count}' for name, count in sorted(by_ecosystem.items())]
    lines += ['', '## Licence counts', '', 'Each identifier in a compound expression is counted; totals can exceed package counts.', '']
    lines += [f'- {name}: {count}' for name, count in sorted(counts.items(), key=lambda p: p[0].casefold())]
    lines += ['', '## Package notices', '']
    for e in entries:
        lines += [f"### {e['name']} {e['version']} ({e['ecosystem']})", '',
                  f"- Declared licence: {e['licence']}", f"- Declaration source: {e['source']}"]
        if not e['files']:
            lines += ['- licence text not bundled; see declaration source above.', '']
            continue
        lines += ['']
        for path, content in e['files']:
            fence = '`' * max(3, max((len(x) for x in re.findall(r'`+', content)), default=0) + 1)
            lines += [f'#### {path}', '', fence, content.rstrip('\n'), fence, '']
    return '\n'.join(lines) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app-contents', type=pathlib.Path, required=True,
                        help="The app bundle's Contents folder")
    parser.add_argument('--repo', type=pathlib.Path, required=True,
                        help='The repository root this build came from')
    parser.add_argument('--out', type=pathlib.Path, required=True,
                        help='Output file, e.g. THIRD-PARTY-NOTICES.md')
    args = parser.parse_args(argv)
    if not args.app_contents.is_dir():
        print(f'error: missing input: app Contents folder {args.app_contents}', file=sys.stderr)
        return 1
    if not args.repo.is_dir():
        print(f'error: missing input: repository folder {args.repo}', file=sys.stderr)
        return 1
    try:
        entries = python_packages(args.app_contents) + npm_packages(args.repo) \
            + rust_packages(args.app_contents, args.repo) + tools(args.app_contents)
    except FileNotFoundError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 1
    args.out.write_text(render(entries), encoding='utf-8')
    return 0


if __name__ == '__main__':
    sys.exit(main())