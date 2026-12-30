"""Validate reviewed egg data and freeze a portable, data-only release."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from egg_progress import Progress, operation

PROJECT = Path(__file__).resolve().parent
WEBSITE = Path(os.environ.get('CMBIRDS_WEBSITE', PROJECT.parent / 'ericlaslo-website')).resolve()
if not (WEBSITE / 'egg_search.py').is_file():
    raise ImportError('Set CMBIRDS_WEBSITE to the updated ericlaslo-website checkout.')
sys.path.insert(0, str(WEBSITE))

import discovery
import egg_reader_check
from egg_collection import INDEX, SCAN_DIR, blob_name
from publisher_history import unique_object
from reader_files import json_bytes, safe_path, write_changed

HASH = re.compile('[0-9a-f]{64}')
DATA = re.compile(r'egg-reader/data/([0-9a-f]{2})/(\1[0-9a-f]{62})\.json')
ALIASES = SCAN_DIR + '/.htaccess'


def digest(raw):
    return sha256(raw).hexdigest()


def decode(raw):
    return json.loads(raw, object_pairs_hook=unique_object)


def read_json(path):
    with operation('Read local JSON', path):
        return decode(path.read_bytes())


def checked_maps(catalogue):
    parts = discovery.egg_sitemaps(catalogue)
    script = WEBSITE / 'dist' / egg_reader_check.SCRIPT
    with operation('Check canonical URLs', script):
        count = egg_reader_check.check_canonicals(script.read_bytes(), parts)
    print(f'Checked {count:,} canonical URLs in {len(parts)} egg sitemap file(s).', flush=True)
    return parts


def scan_path(name):
    parts = name.split('/')
    if (not name.startswith(SCAN_DIR + '/') or len(parts) < 4 or parts[2].casefold() == 'dates'
            or not re.search(r'\.jpe?g\Z', name, re.I)
            or re.search(r'\.(?:php\w*|phtml|pht|phar|cgi|pl|shtml)(?:\.|$)', name, re.I)
            or any(not part or part.startswith('.') or part.endswith((' ', '.')) for part in parts)
            or re.search(r'[\\:<>"|?*\x00-\x1f]', name)):
        raise ValueError(f'Unsafe egg scan: {name!r}')
    return name


def check_dependency(name):
    if not DATA.fullmatch(name):
        scan_path(name)


def redirects(retired):
    lines = ['# Egg-slip image aliases']
    for name, info in sorted(retired.items()):
        target = info['target']
        for path in (name, target):
            if not re.fullmatch(r'scans/eggs/[A-Za-z0-9_()/.-]+\.jpg', scan_path(path)) or '..' in path:
                raise ValueError(f'Unexpected scan alias: {path}')
        if target in retired or not HASH.fullmatch(info['sha256']):
            raise ValueError(f'Invalid or chained scan alias: {name}')
        lines.append('RedirectMatch 302 ^(/birds)?/' + re.escape(name) + '$ $1/' + target)
    return ('\n'.join(lines) + '\n').encode('ascii')


def merge_rules(before, retired):
    rules = redirects(retired).splitlines()
    extra = []
    for rule in rules[1:]:
        pattern = rule.split(b' ')[2]
        matches = [line for line in before.splitlines() if pattern in line]
        if matches and matches != [rule]:
            raise ValueError('Conflicting scan redirect: ' + pattern.decode())
        if not matches:
            extra.append(rule)
    if not extra:
        return before
    separator = b'\n' if before and not before.endswith(b'\n') else b''
    return before + separator + rules[0] + b'\n' + b'\n'.join(extra) + b'\n'


def local_path(root, name):
    path = safe_path(root, name)
    if path != root.resolve() / name:
        raise ValueError(f'Unexpected link in release: {name}')
    return path


@dataclass
class Release:
    root: Path
    catalogue: bytes
    bases: list
    retired: dict
    files: dict
    maps: dict

    @property
    def identity(self):
        return digest(self.catalogue)

    def manifest(self):
        return json_bytes(dict(version=1, catalogue=self.identity, bases=self.bases,
                               redirects=self.retired, files=self.files))

    @classmethod
    def inspect(cls, root, catalogue, bases, retired, *, source=None, progress=None):
        """Follow the catalogue graph. Never trust a directory listing or legacy upload list."""
        master = decode(catalogue)
        maps = checked_maps(catalogue)
        if not bases or any(not HASH.fullmatch(base) for base in bases):
            raise ValueError('An explicit preceding catalogue SHA-256 is required')
        families = {place['family'].casefold() for place in master['locations']}
        files = {}
        records = {}
        scans = {}
        links = []
        history = set()

        def verified(name, expected):
            destination = local_path(root, name)
            path = destination
            if source is not None:
                incoming = local_path(source, name)
                if incoming.is_file():
                    path = incoming
            with operation('Read and hash local dependency', path):
                raw = path.read_bytes()
                if digest(raw) != expected:
                    raise ValueError(f'Wrong SHA-256: {name}')
            if name.startswith(SCAN_DIR + '/') and not raw.startswith(b'\xff\xd8\xff'):
                raise ValueError(f'Expected a JPEG: {name}')
            if path != destination:
                if destination.exists() and destination.read_bytes() != raw:
                    raise ValueError(f'Immutable dependency changed. Use a new filename: {name}')
                if not destination.exists():
                    write_changed(destination, raw)
            return raw

        def data(key):
            if not HASH.fullmatch(key):
                raise ValueError('Invalid egg data digest')
            name = blob_name('data', key, 'json')
            with operation('Validate record or history JSON', name):
                value = decode(verified(name, key))
            if progress and name not in files:
                progress.advance()
            files[name] = key
            return value

        for place in master['locations']:
            values = data(place['data'])
            if not isinstance(values, dict) or set(values) != set(place['keys']):
                raise ValueError(f"Record keys disagree with catalogue: {place['species']}")
            for key, record in values.items():
                route = place['family'], place['species'], key
                if route in records or not isinstance(record['cards'], list) or not isinstance(record['catalogue'], list):
                    raise ValueError(f'Invalid or duplicate record: {route}')
                records[route] = record['cards']
                for card in record['cards']:
                    if not card['id'] or not isinstance(card['scans'], list):
                        raise ValueError(f'Incomplete card: {route}')
                    if card['current'] is not None and not isinstance(card['current'], dict):
                        raise ValueError(f'Invalid transcription: {route}')
                    if 'history' in card:
                        history.add(card['history'])
                    links.extend(card.get('related', []))
                    if 'replacedBy' in card:
                        links.append(card['replacedBy'])
                    for scan in card['scans']:
                        name = scan_path(scan['path'])
                        revision = scan['revision']
                        if (name.split('/')[2].casefold() not in families or not HASH.fullmatch(revision)
                                or scans.setdefault(name, revision) != revision):
                            raise ValueError(f'Unverified or conflicting scan: {name}')
        for link in links:
            route = link['family'], link['species'], link['key']
            if not any(c['id'] == link['label'] and c['current'] for c in records.get(route, ())):
                raise ValueError(f'Broken related card link: {route}')
        for key in sorted(history):
            entries = data(key)
            if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
                raise ValueError(f'Invalid transcription history: {key}')
        redirects(retired)
        for name, info in retired.items():
            if name in scans or scans.get(info['target']) != info['sha256']:
                raise ValueError(f'Invalid replacement scan: {name}')
        if len({name.casefold() for name in scans}) != len(scans):
            raise ValueError('Case collision in public scan names')
        if source is not None:
            # Resolve parents before worker threads start. On Windows, resolving a
            # missing path while another thread creates its parent can lose a component.
            for folder in sorted({name.rsplit('/', 1)[0] for name in scans}):
                local_path(root, folder).mkdir(parents=True, exist_ok=True)

        def check_scan(name):
            verified(name, scans[name])
            if progress:
                progress.advance()
        with ThreadPoolExecutor(max_workers=5) as pool:
            for _ in pool.map(check_scan, scans):
                pass
        files.update(scans)
        return cls(root, catalogue, sorted(set(bases)), retired, dict(sorted(files.items())), maps)


def prepare(work, source, bases, retired, *, legacy_files=None):
    """Atomically select a verified graph. Old manifests keep their original parent binding."""
    catalogue = local_path(source, INDEX).read_bytes()
    identity = digest(catalogue)
    pending = list(bases)
    seen = set()
    while pending:
        base = pending.pop()
        if not HASH.fullmatch(base):
            raise ValueError('Invalid base catalogue SHA-256')
        if base == identity:
            raise ValueError('Refusing to prepare a known predecessor as a new release')
        if base in seen:
            continue
        seen.add(base)
        parent = work / 'releases' / base / 'manifest.json'
        if parent.exists():
            pending.extend(decode(parent.read_bytes())['bases'])
    release = Release.inspect(work / 'pool', catalogue, bases, retired, source=source)
    if legacy_files is not None:
        from egg_collection import ASSETS
        if (len(set(legacy_files)) != len(legacy_files)
                or set(legacy_files).difference(ASSETS) != {INDEX, *release.files}):
            raise ValueError('Legacy manifest differs from reviewed catalogue dependencies')
    folder = work / 'releases' / release.identity
    manifest = release.manifest()
    path = folder / 'manifest.json'
    if path.exists() and path.read_bytes() != manifest:
        raise ValueError('This catalogue is already bound to a different release or base')
    # Validate the persisted copy before selecting it. An interrupted import can
    # leave reusable files in the pool but cannot replace the last ready pointer.
    write_changed(folder / 'catalogue.json', catalogue)
    write_changed(path, manifest)
    if (folder / 'catalogue.json').read_bytes() != catalogue or path.read_bytes() != manifest:
        raise ValueError('Incomplete local release')
    write_changed(work / 'ready.json', json_bytes(dict(catalogue=release.identity, seal=digest(manifest))))
    return release


def load(work):
    with operation('Validate selected release', work / 'ready.json'):
        ready = read_json(work / 'ready.json')
        if not HASH.fullmatch(ready['catalogue']) or not HASH.fullmatch(ready['seal']):
            raise ValueError('Invalid selected release')
    folder = work / 'releases' / ready['catalogue']
    with operation('Validate release manifest', folder / 'manifest.json'):
        raw = (folder / 'manifest.json').read_bytes()
        if digest(raw) != ready['seal']:
            raise ValueError('Prepared manifest changed')
        manifest = decode(raw)
        total = len(manifest['files'])
    with operation('Validate local catalogue', folder / 'catalogue.json'):
        catalogue = (folder / 'catalogue.json').read_bytes()
        if digest(catalogue) != ready['catalogue']:
            raise ValueError('Prepared catalogue changed')
        with Progress('Local SHA-256', total) as progress:
            release = Release.inspect(work / 'pool', catalogue, manifest['bases'], manifest['redirects'],
                                      progress=progress)
        if release.manifest() != raw:
            raise ValueError('Prepared catalogue or dependency list changed')
    return release
