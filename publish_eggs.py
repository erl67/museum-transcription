"""Publish a reviewed egg-slip catalogue, its dependencies, redirects and sitemap."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
from pathlib import Path
import posixpath
import stat
import sys
from threading import Event

from egg_progress import Progress, failure, operation
import egg_release as release
from egg_release import WEBSITE
import egg_search
import publish_webpage as website
from egg_collection import INDEX
from publisher_history import checksum
from reader_files import json_bytes, write_changed

WORK = release.PROJECT / 'private/egg-publish'


class SftpPaths:
    """Paramiko errors often omit the server path, including both ends of a rename."""
    def __init__(self, channel):
        self.channel = channel

    def __getattr__(self, method):
        call = getattr(self.channel, method)
        if method not in {'lstat', 'normalize', 'listdir_attr', 'mkdir', 'rmdir', 'open', 'utime',
                          'chmod', 'rename', 'posix_rename', 'remove'}:
            return call

        def checked(path, *args, **kwargs):
            target = f'{path} -> {args[0]}' if method in ('rename', 'posix_rename') else path
            with operation(f'SFTP {method}', target):
                return call(path, *args, **kwargs)
        return checked


class ReportingSite(egg_search.SearchSite):
    def __init__(self, client, sftp, **kwargs):
        super().__init__(client, SftpPaths(sftp), **kwargs)

    def read(self, name):
        with operation('Read hosted file', name):
            return super().read(name)

    def require(self, name, expected):
        with operation('Verify hosted file', name):
            super().require(name, expected)

    def replace(self, name, previous, content):
        with operation('Stage and replace hosted file', name):
            super().replace(name, previous, content)


class EggSite(ReportingSite):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.allowed = set()

    def writable(self, name):
        return name in (INDEX, release.ALIASES) or super().writable(name)

    def readable(self, name):
        return name in self.allowed

    def inventory(self, files):
        """Check only selected paths. A missing directory means all its children are new."""
        folders = defaultdict(set)
        for name in files:
            release.check_dependency(name)
            folder, leaf = posixpath.split(name)
            folders[folder].add(leaf)
        result, checked = {}, set()
        with Progress('SFTP inventory', len(folders), 'folders') as progress:
            for folder, leaves in folders.items():
                for entry in self._list_folder(folder, checked):
                    if entry.filename in leaves:
                        name = folder + '/' + entry.filename
                        if not stat.S_ISREG(entry.st_mode) or name in result:
                            raise ValueError(f'Unsafe dependency: {name}')
                        result[name] = (entry.st_size, entry.st_mtime)
                progress.advance()
        return result

    def _list_folder(self, folder, checked):
        path = self.root
        try:
            for part in folder.split('/'):
                path = posixpath.join(path, part)
                if path not in checked:
                    with operation('Check SFTP directory', path):
                        if not stat.S_ISDIR(self.sftp.lstat(path).st_mode) or self.sftp.normalize(path) != path:
                            raise ValueError(f'Unsafe dependency directory: {path}')
                    checked.add(path)
            with operation('List SFTP directory', path):
                return self.sftp.listdir_attr(path)
        except FileNotFoundError:
            return ()

    def verify_dependencies(self, entries, expected, phase):
        """Check each digest immediately. Stop scheduling reads on the first failure."""
        if not entries:
            return
        workers = 1 if len(entries) < 5 else 4
        stop = Event()

        def batch(names):
            with ExitStack() as stack:
                with operation('Open SFTP verification channel for', names[0]):
                    channel = self.sftp
                    if workers > 1:
                        channel = SftpPaths(stack.enter_context(self.client.open_sftp()))
                        channel.get_channel().settimeout(90)
                for name in names:
                    if stop.is_set():
                        return
                    with operation(phase, name):
                        item = self.fingerprint(channel, name, entries[name])
                        if item.sha256 != expected[name]:
                            raise ValueError(f'Dependency differs from the reviewed release: {name}')
                        progress.advance()

        names = list(entries)
        with Progress(phase, len(names)) as progress:
            if workers == 1:
                batch(names)
                return
            with ThreadPoolExecutor(max_workers=workers) as pool:
                try:
                    jobs = [pool.submit(batch, names[i::workers]) for i in range(workers)]
                    for job in as_completed(jobs):
                        job.result()
                finally:
                    stop.set()

    def upload(self, root, names):
        for name in names:
            release.check_dependency(name)
            if name not in self.allowed:
                raise ValueError(f'Unapproved egg upload: {name}')
        if names:
            target = website.DESTINATION + ('/' + names[0] if len(names) == 1 else '')
            with operation(f'rclone copy {len(names):,} dependencies from {root}', target):
                self.copy_files(root, names, website.DESTINATION)


def cached_files(path, catalogue):
    if not path.exists():
        print('No completed SFTP verification receipt. Checking every existing file.', flush=True)
        return {}
    with operation('Validate verification receipt', path):
        try:
            receipt = release.read_json(path)
            state = receipt['state']
            if (receipt['checksum'] == checksum(state) and state['destination'] == website.DESTINATION
                    and isinstance(state['catalogues'], list) and catalogue in state['catalogues']
                    and isinstance(state['files'], dict)):
                return state['files']
        except (ValueError, KeyError, TypeError):
            pass  # Invalid receipt. No file can skip verification on this evidence.
        print(f'Invalid or inapplicable receipt {path}. Checking every existing file.', flush=True)
        return {}


def dependencies(site, selected, work, base, *, full=False):
    """Use only verified, unchanged fingerprints. Never overwrite a conflicting public JPEG."""
    receipt = work / 'verified.json'
    if full:
        print('Full verification requested. Ignoring the SFTP verification receipt.', flush=True)
        # A failed full audit can expose damage with unchanged size and mtime.
        # Never let an ordinary retry fall back to that same receipt.
        if receipt.exists():
            with operation('Invalidate old receipt before full verification', receipt):
                write_changed(receipt, json_bytes({'status': 'full verification pending'}))
    known = {} if full else cached_files(receipt, base)
    files = selected.files
    site.allowed = set(files) | set(selected.retired)
    existing = site.inventory(files)
    missing = sorted(files.keys() - existing.keys())
    verify = {name: attrs for name, attrs in existing.items()
              if known.get(name) != [*attrs, files[name]]}
    print(f'{len(missing):,} new dependencies, {len(existing) - len(verify):,} cached, '
          f'{len(verify):,} existing files to read over SFTP and hash locally '
          f'({sum(size for size, _ in verify.values()) / 1e9:.2f} GB).', flush=True)
    site.verify_dependencies(verify, files, 'SFTP read and SHA-256 (existing)')
    site.upload(selected.root, missing)
    if missing:
        uploaded = site.inventory(missing)
        for name in missing:
            if name not in uploaded:
                raise ValueError(f'Incomplete dependency transfer. Missing after rclone copy: {name}')
        site.verify_dependencies(uploaded, files, 'SFTP read and SHA-256 (uploaded)')
        existing.update(uploaded)
    final = site.inventory(files)
    for name in files:
        if existing[name] != final.get(name):
            raise ValueError(f'SFTP dependency changed during verification: {name} '
                             f'(size, mtime) {existing[name]} -> {final.get(name)}')
    state = dict(destination=website.DESTINATION, catalogues=[base, selected.identity],
                 files={name: [*attrs, files[name]] for name, attrs in existing.items()})
    with operation('Save verification receipt', receipt):
        write_changed(receipt, json_bytes(dict(state=state, checksum=checksum(state))))


def install_redirects(site, selected, work):
    if not selected.retired:
        return
    previous = site.read(release.ALIASES)
    updated = release.merge_rules(previous or b'', selected.retired)
    for old, info in selected.retired.items():
        replacement = site.read(info['target'])
        prior = site.read(old)
        if (not replacement or release.digest(replacement) != info['sha256']
                or prior is not None and release.digest(prior) != info['sha256']):
            raise ValueError(f'Unverified scan replacement: {old}')
    if previous and previous != updated:
        write_changed(work / 'backups' / (release.digest(previous) + '.htaccess'), previous)
    site.require(INDEX, selected.catalogue)
    site.replace(release.ALIASES, previous, updated)
    for old, info in selected.retired.items():
        prior = site.read(old)
        if prior is None:
            continue
        site.require(INDEX, selected.catalogue)
        site.require(release.ALIASES, updated)
        site.require(info['target'], prior)
        if release.digest(prior) != info['sha256']:
            raise ValueError(f'Retired scan changed: {old}')
        site.require(old, prior)
        with operation('Remove retired scan', old):
            site.sftp.remove(site.path(site.sftp, old))
        site.require(old, None)


def publish(site, selected, work, *, full=False):
    current = site.read(INDEX)
    if not current or (current != selected.catalogue and release.digest(current) not in selected.bases):
        raise ValueError(f'Unexpected hosted catalogue at {INDEX}. Refusing to replace a different or newer release.')
    with operation('Plan sitemap update', egg_search.MASTER):
        plan = egg_search.MapPlan.prepare(site, selected.catalogue, selected.maps)
    if selected.retired:
        with operation('Check scan redirects', release.ALIASES):
            release.merge_rules(site.read(release.ALIASES) or b'', selected.retired)
    dependencies(site, selected, work, release.digest(current), full=full)
    site.require(egg_search.MASTER, plan.previous)
    site.replace(INDEX, current, selected.catalogue)
    with operation('Install scan redirects', release.ALIASES):
        install_redirects(site, selected, work)
    with operation('Publish and verify egg sitemaps', egg_search.MASTER):
        plan.publish(site)


def repair(site):
    catalogue = site.read(INDEX)
    if not catalogue:
        raise ValueError(f'Missing published catalogue: {INDEX}')
    with operation('Generate egg sitemaps from hosted catalogue', INDEX):
        maps = release.checked_maps(catalogue)
    with operation('Repair and verify egg sitemaps', egg_search.MASTER):
        plan = egg_search.MapPlan.prepare(site, catalogue, maps)
        plan.publish(site)


def run(selected, work, *, upload=False, full=False):
    print(f'Release {selected.identity}, {len(selected.files):,} dependencies, '
          f'{len(selected.retired)} scan aliases.', flush=True)
    if upload:
        with ExitStack() as stack:
            with operation('Prepare login and rclone', website.DESTINATION):
                login = website.publisher_login(None)
                command, env = website.rclone_command(None, login=login)
            with operation('Open SFTP and acquire publication lock', website.DESTINATION):
                site = stack.enter_context(egg_search.session(login, False, site_type=EggSite, command=command, env=env))
            publish(site, selected, work, full=full)
        print('Verified the published egg release and sitemap.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    prepare = actions.add_parser('prepare', help='Import a reviewed catalogue and its new dependencies locally')
    prepare.add_argument('--source', type=Path, required=True, help='Root containing egg-reader/catalogue.json')
    prepare.add_argument('--base', required=True, help='Preceding catalogue SHA-256 or path to its catalogue.json')
    prepare.add_argument('--redirects', type=Path, help='Verified retired scan ledger, when names changed')
    actions.add_parser('check', help='Revalidate the selected local release without connecting')
    send = actions.add_parser('publish', help='Transfer missing dependencies and switch the catalogue and sitemap')
    send.add_argument('--full', action='store_true', help='Rehash all hosted dependencies, ignoring cached fingerprints')
    actions.add_parser('repair-sitemap', help='Refresh only the egg sitemap from the current hosted catalogue')
    args = parser.parse_args()
    with ExitStack() as stack:
        with operation('Acquire shared workstation lock', website.WORK / 'correspondence.lock'):
            stack.enter_context(website.workstation_lock())
        if args.action == 'repair-sitemap':
            with ExitStack() as remote:
                with operation('Open SFTP and acquire publication lock', website.DESTINATION):
                    site = remote.enter_context(egg_search.session(website.publisher_login(None), False,
                                                                   site_type=ReportingSite))
                repair(site)
            print('Verified the egg sitemap against the hosted catalogue.')
            return
        if args.action == 'prepare':
            base = args.base if release.HASH.fullmatch(args.base) else release.digest(Path(args.base).read_bytes())
            retired = release.read_json(args.redirects) if args.redirects else {}
            with operation('Prepare reviewed release', args.source / INDEX):
                selected = release.prepare(WORK, args.source, [base], retired)
        else:
            selected = release.load(WORK)
        run(selected, WORK, upload=args.action == 'publish', full=getattr(args, 'full', False))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        sys.exit(f'Egg publication stopped: {failure(exc)}')
