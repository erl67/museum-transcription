"""Both real publishing entry points against one temporary SFTP document root."""
from contextlib import nullcontext
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

if not (Path(os.environ.get('CMBIRDS_WEBSITE', Path(__file__).resolve().parent.parent / 'ericlaslo-website'))
        / 'egg_search.py').is_file():
    raise unittest.SkipTest('Set CMBIRDS_WEBSITE for the two-project publishing tests')

import publish_eggs as eggs
import egg_release as release
import egg_progress
import discovery
import egg_search
import egg_reader_check
import egg_collection
import publish_webpage as web
from qa.test_atlas import LocalSFTP
from reader_files import json_bytes, write_changed

PART = 'sitemap-eggs-1.xml'
FRONT = 'scans/eggs/Family/Genus_one/JPEG/Genus_one_E001.jpg'
OLD = FRONT.replace('001', '000')
JPEG = b'\xff\xd8\xffverified scan'
OTHER = 'sitemap-unrelated-1.xml'


def package(root, *, current=False):
    def data(obj):
        raw = json_bytes(obj)
        key = release.digest(raw)
        write_changed(root / egg_collection.blob_name('data', key, 'json'), raw)
        return key
    locations = []
    keys = ['E001', 'Card + / á %&~*' if current else 'Removed']
    for family, species, values in [('Family', 'Genus one', keys),
                                    ('New' if current else 'Previous', 'Species two' if current else 'Species old', ['E2'])]:
        records = {}
        for key in values:
            card = dict(id=key, current={'text': 'updated' if current else 'earlier'}, scans=[])
            if key == 'E001':
                path = FRONT if current else OLD
                card['scans'].append(dict(path=path, revision=release.digest(JPEG), side=1))
                write_changed(root / path, JPEG)
                if current:
                    card['history'] = data([dict(text='earlier')])
            records[key] = dict(cards=[card], catalogue=[])
        locations.append(dict(family=family, species=species, keys=values, data=data(records)))
    raw = json_bytes(dict(version=1, locations=locations))
    write_changed(root / eggs.INDEX, raw)
    for name in egg_collection.ASSETS:
        write_changed(root / name, b'stale staged reader')
    return raw


def hashes(root):
    return {p.relative_to(root).as_posix(): release.digest(p.read_bytes()) for p in root.rglob('*') if p.is_file()}


class Publishing(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch('sys.stdout', new_callable=StringIO))
        self.work = self.root / 'private'
        self.source = self.root / 'reviewed'
        self.old = package(self.root / 'previous')
        self.new = package(self.source, current=True)
        self.ledger = {OLD: dict(target=FRONT, sha256=release.digest(JPEG))}
        self.selected = release.prepare(self.work, self.source, [release.digest(self.old)], self.ledger)
        self.parts = discovery.egg_sitemaps(self.new)
        self.dist = self.root / 'website/dist'
        for name in {*web.EGG_ASSETS, *web.HOMEPAGE_EXTRAS, *web.FIELD_NOTES_ASSETS,
                     *web.taxidermy.ASSETS, *web.ornis.ASSETS, *discovery.ATLAS_SCRIPTS, 'index.html'}:
            raw = (web.PROJECT / 'dist' / name).read_bytes() if name in web.EGG_ASSETS else b'website'
            write_changed(self.dist / name, raw)
        studies = getattr(discovery, 'STUDY_PAGES', {})
        if studies:
            self.enterContext(patch('discovery.study_paths', side_effect=lambda name, page: [name + '?study=1']))
        for group in set(discovery.GROUPS) - {'pages', 'eggs'} - set(studies):
            self.enterContext(patch.object(discovery.Catalogues, group, return_value=[f'{group}/?id=1']))
        self.enterContext(patch('discovery.fetch', side_effect=AssertionError('Unexpected public network access')))
        self.enterContext(patch('discovery_publish.deploy'))  # Other readers have separate metadata tests.
        self.enterContext(patch.object(web, 'WORK', self.root / 'web-work'))
        self.enterContext(patch.object(web, 'PROJECT', self.dist.parent))
        self.enterContext(patch.object(eggs, 'WORK', self.work))
        self.enterContext(patch.object(web, 'publisher_login', return_value=('test', 'fixture')))
        self.enterContext(patch.object(web, 'rclone_command', return_value=(['local'], {})))
        self.enterContext(patch.object(web, 'transfer_batches', side_effect=self.web_copy))
        self.enterContext(patch.object(eggs.EggSite, 'copy_files', side_effect=self.copy))
        self.enterContext(patch('birds_backup_sftp.connect', side_effect=lambda **kw: nullcontext(self.client)))
        self.reset_site('host')

    def reset_site(self, name):
        self.sftp = LocalSFTP(self.root / name)
        self.site = self.sftp.home / 'public_html/birds'
        self.client = Mock()
        self.client.open_sftp.side_effect = lambda: nullcontext(self.sftp)
        shutil.copytree(self.root / 'previous', self.site)
        for path in egg_collection.ASSETS:
            write_changed(self.site / path, b'current hosted presentation')
        write_changed(self.site / release.ALIASES, b'# retain this rule\n')
        write_changed(self.site / PART, discovery.egg_sitemaps(self.old)[PART])
        write_changed(self.site / OTHER, b'unrelated map')
        write_changed(self.site / 'other/item', b'private sentinel')
        index = discovery.xml([OTHER, PART, 'sitemap-atlas-1.xml.gz'], index=True)
        write_changed(self.site / 'sitemap.xml', index.replace(b'</loc>', b'</loc><lastmod>2026-01-02</lastmod>', 1))
        self.transfers = []

    def copy(self, source, names, destination):
        self.assertEqual(destination, web.DESTINATION)
        for name in names:
            self.transfers.append(name)
            write_changed(self.site / name, (source / name).read_bytes())

    def web_copy(self, source, batches, dry_run, command, destination, env, **kwargs):
        self.assertFalse(dry_run)
        for _, files in batches:
            self.copy(source, files, destination)

    def website(self, *flags):
        with patch.object(sys, 'argv', ['website', 'publish', '--web-only', *flags]):
            web.main()

    def command(self, *args):
        with patch.object(sys, 'argv', ['publish_eggs.py', *args]):
            eggs.main()

    def remote(self):
        return eggs.EggSite(self.client, self.sftp)

    def publish(self, full=False):
        before = hashes(self.site)
        index = (self.site / 'sitemap.xml').stat().st_mtime_ns
        self.transfers.clear()
        self.command('publish', *(['--full'] if full else []))
        self.assertTrue(set(self.transfers) <= self.selected.files.keys())
        self.assertEqual((self.site / eggs.INDEX).read_bytes(), self.new)
        self.assertEqual((self.site / PART).read_bytes(), self.parts[PART])
        self.assertEqual(index, (self.site / 'sitemap.xml').stat().st_mtime_ns)
        after = hashes(self.site)
        self.assertEqual({n: after[n] for n in self.selected.files}, self.selected.files)
        for name, value in before.items():
            if name not in (OLD, release.ALIASES, PART, eggs.INDEX):
                self.assertEqual(after[name], value, name)
        self.assertFalse((self.site / OLD).exists())
        self.assertTrue((self.site / release.ALIASES).read_bytes().startswith(b'# retain this rule\n'))
        self.assertIn(FRONT.encode(), (self.site / release.ALIASES).read_bytes())

    def orders(self, full):
        self.website()
        self.publish(full)
        first = hashes(self.site)
        self.reset_site('second')
        self.publish(full)
        self.website()
        self.assertEqual(first, hashes(self.site))
        self.assertIn(OTHER, egg_search.index_entries((self.site / 'sitemap.xml').read_bytes()))
        self.assertEqual((self.site / PART).read_bytes(), self.parts[PART])
        egg_reader_check.reader_snapshot(self.site, self.parts)

    def test_both_full_orders(self):
        self.orders(True)

    def test_both_incremental_orders(self):
        self.orders(False)

    def test_repeat_and_stale_presentation(self):
        self.publish()
        before = hashes(self.site)
        self.publish()
        self.assertEqual(self.transfers, [])
        self.assertEqual(before, hashes(self.site))
        self.website()
        first = hashes(self.site)
        self.website()
        self.assertEqual(first, hashes(self.site))
        self.publish()
        self.assertEqual(first, hashes(self.site))

    def test_reader_only_and_repair_ignore_staged_package(self):
        before = hashes(self.site)
        self.website('--eggs')
        after = hashes(self.site)
        self.assertEqual({name for name in after if before.get(name) != after[name]}, set(web.EGG_ASSETS))
        self.assertEqual((self.site / eggs.INDEX).read_bytes(), self.old)
        write_changed(self.site / PART, self.parts[PART])
        self.transfers.clear()
        self.command('repair-sitemap')
        self.assertEqual(self.transfers, [])
        self.assertEqual(after, hashes(self.site))

    def test_stale_release_and_unexpected_base(self):
        self.publish()
        older = release.Release.inspect(self.root / 'previous', self.old, ['a' * 64], {})
        before = hashes(self.site)
        with self.assertRaisesRegex(ValueError, 'Unexpected hosted catalogue'):
            eggs.publish(self.remote(), older, self.work, full=True)
        self.assertEqual(before, hashes(self.site))

    def test_delta_import_preserves_history_reuses_pool_and_keeps_previous_ready_on_failure(self):
        self.publish()
        delta = self.root / 'delta'
        catalogue = json.loads(self.new)
        place = catalogue['locations'][0]
        def data_name(key):
            return egg_collection.blob_name('data', key, 'json')
        records = json.loads((self.source / data_name(place['data'])).read_bytes())
        card = records['E001']['cards'][0]
        history = json.loads((self.source / data_name(card['history'])).read_bytes())
        history.append(card['current'])
        card['current'] = dict(text='latest reviewed')
        card['history'] = release.digest(json_bytes(history))
        place['data'] = release.digest(json_bytes(records))
        write_changed(delta / eggs.INDEX, json_bytes(catalogue))
        write_changed(delta / data_name(place['data']), json_bytes(records))
        args = ('prepare', '--source', str(delta), '--base', str(self.source / eggs.INDEX))
        pointer = self.work / 'ready.json'
        before = pointer.read_bytes()
        with self.assertRaises(FileNotFoundError):
            self.command(*args)
        self.assertEqual(before, pointer.read_bytes())
        write_changed(delta / data_name(card['history']), json_bytes(history))
        self.command(*args)
        self.command('check')
        self.transfers.clear()
        self.command('publish')
        self.assertEqual(set(self.transfers), {data_name(place['data']), data_name(card['history'])})
        self.assertEqual((self.site / eggs.INDEX).read_bytes(), json_bytes(catalogue))
        self.assertIn(FRONT.encode(), (self.site / release.ALIASES).read_bytes())
        with self.assertRaisesRegex(ValueError, 'known predecessor'):
            self.command('prepare', '--source', str(self.source), '--base', str(delta / eggs.INDEX))
        with self.assertRaisesRegex(ValueError, 'known predecessor'):
            self.command('prepare', '--source', str(self.root / 'previous'), '--base', str(delta / eggs.INDEX))
        self.assertEqual(release.load(self.work).catalogue, json_bytes(catalogue))

    def test_conflicting_redirect_and_interrupted_rename(self):
        aliases = self.site / release.ALIASES
        before = aliases.read_bytes()
        aliases.write_bytes(release.redirects(self.ledger).replace(b'302', b'301'))
        with self.assertRaisesRegex(ValueError, 'Conflicting'):
            self.command('publish')
        self.assertFalse(self.transfers)
        self.assertEqual((self.site / eggs.INDEX).read_bytes(), self.old)
        aliases.write_bytes(before)
        original = self.sftp.posix_rename
        def stop(source, destination):
            if destination.endswith('/' + release.ALIASES):
                raise OSError('alias interrupted')
            original(source, destination)
        with patch.object(self.sftp, 'posix_rename', side_effect=stop), self.assertRaises(OSError):
            self.command('publish')
        self.assertTrue((self.site / OLD).exists())
        self.assertEqual(aliases.read_bytes(), before)
        self.publish(full=True)
        self.assertFalse(self.transfers)
        self.assertEqual((self.work / 'backups' / (release.digest(before) + '.htaccess')).read_bytes(), before)

    def test_reader_changed_while_preparing_and_remote_verification(self):
        page = self.dist / egg_reader_check.PAGE
        original = page.read_bytes()
        def edit_during_preparation(*args, **kwargs):
            page.write_bytes(original + b'<!-- concurrent edit -->')
            return ['local'], {}
        with patch.object(web, 'rclone_command', side_effect=edit_during_preparation):
            with self.assertRaisesRegex(ValueError, 'reader changed'):
                self.website('--eggs')
        self.assertFalse(self.transfers)
        page.write_bytes(original)
        def corrupt(*args, **kwargs):
            self.web_copy(*args, **kwargs)
            (self.site / egg_reader_check.SCRIPT).write_bytes(b'bad remote script')
        with patch.object(web, 'transfer_batches', side_effect=corrupt):
            with self.assertRaisesRegex(ValueError, 'verification'):
                self.website('--eggs')
        self.website('--eggs')
        egg_reader_check.reader_snapshot(self.site, discovery.egg_sitemaps(self.old))

    def test_interrupted_dependencies_and_catalogue_race(self):
        def fail(source, names, destination):
            self.copy(source, names[:1], destination)
            raise OSError('interrupted')
        with patch.object(eggs.EggSite, 'copy_files', side_effect=fail), self.assertRaises(OSError):
            self.command('publish')
        self.assertEqual((self.site / eggs.INDEX).read_bytes(), self.old)
        self.assertFalse((self.site / '.egg-publication.lock').exists())
        self.publish()
        self.assertLess(len(self.transfers), len(self.selected.files))
        self.reset_site('race')
        def race(source, names, destination):
            self.copy(source, names, destination)
            (self.site / eggs.INDEX).write_bytes(b'concurrent catalogue')
        with patch.object(eggs.EggSite, 'copy_files', side_effect=race), self.assertRaisesRegex(ValueError, 'changed'):
            self.command('publish')
        self.assertEqual((self.site / eggs.INDEX).read_bytes(), b'concurrent catalogue')

    def test_interrupted_sitemap_fails_then_repairs_without_data(self):
        original = self.sftp.posix_rename
        def interrupt(source, destination):
            if destination.endswith('/' + PART):
                raise OSError('sitemap interrupted')
            original(source, destination)
        with patch.object(self.sftp, 'posix_rename', side_effect=interrupt), self.assertRaises(OSError) as raised:
            self.command('publish')
        error = eggs.failure(raised.exception)
        self.assertIn('SFTP posix_rename', error)
        self.assertIn('/birds/' + PART, error)
        self.assertEqual((self.site / eggs.INDEX).read_bytes(), self.new)
        self.assertNotEqual((self.site / PART).read_bytes(), self.parts[PART])
        self.transfers.clear()
        self.command('repair-sitemap')
        self.assertFalse(self.transfers)
        self.assertEqual((self.site / PART).read_bytes(), self.parts[PART])
        self.publish()
        self.assertFalse(self.transfers)

    def test_new_removed_and_reassigned_routes(self):
        self.publish()
        raw = (self.site / PART).read_text()
        self.assertIn('card=Card+%2B+%2F+%C3%A1+%25%26%7E*', raw)
        self.assertIn('e=E001&amp;family=Family&amp;species=Genus+one', raw)
        self.assertIn('e=E2&amp;family=New&amp;species=Species+two', raw)
        self.assertNotIn('Previous', raw)
        self.assertNotIn('Removed', raw)

    def test_growth_shrink_and_orphan_recovery(self):
        second = 'sitemap-eggs-2.xml'
        root = self.site
        before = (root / 'sitemap.xml').read_bytes()
        large = json_bytes(dict(version=1, locations=[dict(family='F', species='S',
                           keys=[f'E{i:05d}' for i in range(40000)])]))
        (root / eggs.INDEX).write_bytes(large)
        self.command('repair-sitemap')
        self.assertEqual((root / PART).read_bytes().count(b'<url>'), 40000)
        self.assertEqual((root / second).read_bytes().count(b'<url>'), 2)
        grown = (root / 'sitemap.xml').read_bytes()
        self.assertIn(second, egg_search.index_entries(grown))
        self.assertIn(b'<lastmod>2026-01-02</lastmod>', grown)
        (root / eggs.INDEX).write_bytes(self.new)
        self.command('repair-sitemap')
        self.assertFalse((root / second).exists())
        self.assertEqual(set(egg_search.index_entries(before)), set(egg_search.index_entries((root / 'sitemap.xml').read_bytes())))
        (root / second).write_bytes(b'orphaned by interruption')
        self.command('repair-sitemap')
        self.assertFalse((root / second).exists())
        self.assertEqual((root / OTHER).read_bytes(), b'unrelated map')

    def test_concurrent_index_change_during_staging_and_lock(self):
        remote = self.remote()
        with remote.lock():
            with self.assertRaisesRegex(ValueError, 'lock'), self.remote().lock():
                self.fail('Acquired a second publication lock')
        path = self.site / 'sitemap.xml'
        path.write_bytes(discovery.xml([OTHER], index=True))
        changed = path.read_bytes().replace(b'unrelated', b'different')
        original = self.sftp.chmod
        def race(name, mode):
            original(name, mode)
            if 'sitemap.xml.publishing-' in name:
                stamp = path.stat().st_mtime
                path.write_bytes(changed)
                os.utime(path, (stamp, stamp))
        with patch.object(self.sftp, 'chmod', side_effect=race), self.assertRaisesRegex(ValueError, 'changed'):
            self.command('repair-sitemap')
        self.assertEqual(path.read_bytes(), changed)
        self.command('repair-sitemap')
        self.assertIn('sitemap-different-1.xml', egg_search.index_entries(path.read_bytes()))

    def test_allowlists_manifest_and_record_integrity(self):
        remote = self.remote()
        for name in [*web.EGG_ASSETS, 'scans/eggs/../private.jpg', 'scans/eggs/DATES/hidden.jpg',
                     'egg-reader/data/x.js', 'scans/eggs/F/executable.php.jpg', 'sitemap.xml']:
            with self.subTest(name=name), self.assertRaises(ValueError):
                remote.upload(self.source, [name])
        with self.assertRaises(ValueError):
            release.prepare(self.work, self.source, ['1' * 64], self.ledger)
        (self.selected.root / FRONT).write_bytes(b'corrupt')
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            self.command('publish')
        self.assertFalse(self.transfers)
        (self.work / 'releases' / self.selected.identity / 'manifest.json').write_bytes(b'{}')
        with self.assertRaisesRegex(ValueError, 'manifest changed'):
            self.command('publish')

    def test_reject_bad_maps_and_remote_data_before_switch(self):
        self.selected.maps[PART] = self.parts[PART].replace(b'E001', b'E01')
        with self.assertRaisesRegex(ValueError, 'sitemap differs'):
            eggs.publish(self.remote(), self.selected, self.work)
        write_changed(self.site / FRONT, b'corrupt')
        with self.assertRaisesRegex(ValueError, 'differs'):
            self.command('publish', '--full')
        self.assertEqual((self.site / eggs.INDEX).read_bytes(), self.old)
        self.assertFalse(self.transfers)

    def test_receipt_reuse_rehash_and_full_override(self):
        self.publish()
        remote = self.remote()
        receipt = self.work / 'verified.json'
        self.assertEqual(eggs.cached_files(receipt, 'a' * 64), {})
        with patch.object(web, 'DESTINATION', 'another-mirror'):
            self.assertEqual(eggs.cached_files(receipt, self.selected.identity), {})

        def reads(full=False):
            with patch.object(remote, 'fingerprint', wraps=remote.fingerprint) as fingerprint:
                eggs.dependencies(remote, self.selected, self.work, self.selected.identity, full=full)
            return {call.args[1] for call in fingerprint.call_args_list}

        self.assertEqual(reads(), set())
        self.assertIn('0 existing files to read over SFTP', sys.stdout.getvalue())
        scan = self.site / FRONT
        stamp = scan.stat().st_mtime + 10
        os.utime(scan, (stamp, stamp))
        self.assertEqual(reads(), {FRONT})
        receipt.write_bytes(b'{"truncated":')
        self.assertEqual(reads(), set(self.selected.files))
        invalid = json.loads(receipt.read_bytes())
        invalid['checksum'] = '0' * 64
        receipt.write_bytes(json_bytes(invalid))
        self.assertEqual(reads(), set(self.selected.files))
        self.assertEqual(reads(full=True), set(self.selected.files))
        scan.write_bytes(JPEG[:-1] + b'!')
        os.utime(scan, (stamp, stamp))
        with self.assertRaisesRegex(ValueError, 'differs'):
            reads(full=True)
        with self.assertRaisesRegex(ValueError, 'differs'):
            reads()

    def test_hash_progress_while_blocked_and_precise_failure(self):
        self.copy(self.source, self.selected.files, web.DESTINATION)
        notified = Event()
        report = egg_progress.Progress.report
        original = self.sftp.open
        def observe(progress):
            report(progress)
            if progress.label.endswith('(existing)') and progress.thread.is_alive():
                notified.set()
        def timeout(path, mode):
            if path.endswith('/' + FRONT):
                self.assertTrue(notified.wait(3), 'no progress while waiting on SFTP')
                raise TimeoutError('read timed out')
            return original(path, mode)
        with patch.object(egg_progress, 'INTERVAL', .01), patch.object(egg_progress.Progress, 'report', observe), \
                patch.object(self.sftp, 'open', side_effect=timeout), self.assertRaises(TimeoutError) as raised:
            self.command('publish')
        message = eggs.failure(raised.exception)
        for token in ('SFTP read and SHA-256 (existing)', 'SFTP open', '/birds/' + FRONT, 'read timed out'):
            self.assertIn(token, message)
        output = sys.stdout.getvalue()
        for token in ('Local SHA-256', 'SFTP inventory', 'elapsed', 'files/s', 'ETA', '%'):
            self.assertIn(token, output)
        self.assertFalse((self.work / 'verified.json').exists())
        self.assertFalse((self.site / '.egg-publication.lock').exists())
        self.assertEqual((self.site / eggs.INDEX).read_bytes(), self.old)

    def test_four_channel_readback_and_worker_failure(self):
        remote = self.remote()
        files = {FRONT.replace('001', f'{i:03d}'): release.digest(JPEG) for i in range(12)}
        for path in files:
            write_changed(self.site / path, JPEG)
        remote.allowed = set(files)
        entries = remote.inventory(files)
        remote.verify_dependencies(entries, files, 'SFTP test')
        self.assertEqual(self.client.open_sftp.call_count, 4)
        self.assertIn('SFTP test | 12/12 files (100.00%)', sys.stdout.getvalue())
        corrupt = list(entries)[3]
        (self.site / corrupt).write_bytes(JPEG[:-1] + b'!')
        with self.assertRaisesRegex(ValueError, 'differs') as raised:
            remote.verify_dependencies(remote.inventory(files), files, 'SFTP test')
        self.assertIn(f'SFTP test [{corrupt}]', eggs.failure(raised.exception))

    def test_percentage_rate_and_eta(self):
        with patch.object(egg_progress, 'monotonic', side_effect=[1, 1, 5, 9]):
            with egg_progress.Progress('test', 8) as progress:
                for _ in range(2):
                    progress.advance()
                progress.report()
                for _ in range(6):
                    progress.advance()
        output = sys.stdout.getvalue()
        self.assertIn('0/8 files (0.00%) | elapsed 0:00:00 | 0.00 files/s | ETA estimating', output)
        self.assertIn('2/8 files (25.00%) | elapsed 0:00:04 | 0.50 files/s | ETA 0:00:12', output)
        self.assertIn('8/8 files (100.00%) | elapsed 0:00:08 | 1.00 files/s | ETA 0:00:00', output)

    def test_missing_upload_and_changed_final_inventory_report_path(self):
        def incomplete(root, names, destination):
            self.copy(root, set(names) - {FRONT}, destination)
        with patch.object(eggs.EggSite, 'copy_files', side_effect=incomplete), \
                self.assertRaisesRegex(ValueError, 'Missing after rclone copy: ' + FRONT):
            self.command('publish')
        self.assertFalse((self.work / 'verified.json').exists())
        self.copy(self.source, [FRONT], web.DESTINATION)
        remote = self.remote()
        before = remote.inventory(self.selected.files)
        after = dict(before)
        after.pop(FRONT)
        with patch.object(remote, 'inventory', side_effect=[before, after]), \
                self.assertRaisesRegex(ValueError, 'changed during verification: ' + FRONT):
            eggs.publish(remote, self.selected, self.work)
        self.assertFalse((self.work / 'verified.json').exists())
        self.assertEqual((self.site / eggs.INDEX).read_bytes(), self.old)

    def test_workstation_lock_failure_names_path_before_login(self):
        with patch.object(web, 'workstation_lock', side_effect=PermissionError('busy')), \
                self.assertRaises(PermissionError) as raised:
            self.command('publish')
        self.assertIn('correspondence.lock', eggs.failure(raised.exception))
        web.publisher_login.assert_not_called()
