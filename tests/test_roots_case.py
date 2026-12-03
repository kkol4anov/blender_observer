import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from observer.storage import Store
from observer.service import Service
from observer.paths import DiskSpelling, canonical, display_link
from tests.fixtures import make_blend


class RootsCaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.a = self.root / 'ProjectA'; self.a.mkdir()
        self.b = self.root / 'ProjectB'; self.b.mkdir()
        self.lib = make_blend(self.a / 'LibraryMixed.blend')
        self.owner = make_blend(self.a / 'OwnerMixed.blend', ['//LibraryMixed.blend'])
        self.other = make_blend(self.b / 'Other.blend')
        self.store = Store(self.root / 'db.sqlite3')
        self.service = Service(self.store)

    def test_both_scan_modes_replace_other_root_data(self):
        for force in (False, True):
            self.service.scan(self.a)
            self.service.queue(str(self.owner), '//LibraryMixed.blend', self.lib)
            with self.store.connect() as db:
                db.execute("INSERT INTO exchange_rows VALUES('old','a','b','c','d','e')")
            self.store.set_setting('exchange_path', 'old.xlsx')
            self.service.scan(self.b, force=force)
            self.assertEqual([r['path'] for r in self.store.rows('SELECT path FROM files')], [str(self.other)])
            for table in ('links', 'repairs', 'exchange_rows', 'target_status'):
                self.assertFalse(self.store.rows('SELECT * FROM ' + table))
            self.assertEqual(self.store.setting('exchange_path'), '')
            self.assertEqual(self.store.setting('indexed_root'), str(self.b))
            self.assertFalse(any(str(self.a) in r['message'] for r in self.store.rows('SELECT message FROM journal')))

    def test_same_root_preserves_jobs(self):
        self.service.scan(self.a)
        self.service.queue(str(self.owner), '//LibraryMixed.blend', self.lib)
        self.service.scan(self.a, force=True)
        self.assertEqual(len(self.store.rows('SELECT * FROM repairs')), 1)

    def test_invalid_or_pre_cancelled_new_root_preserves_old_data(self):
        self.service.scan(self.a)
        with self.assertRaises(FileNotFoundError):
            self.service.scan(self.root / 'missing')
        self.service.scan(self.b, cancelled=lambda: True)
        self.assertEqual(self.store.setting('indexed_root'), str(self.a))
        self.assertEqual(len(self.store.rows('SELECT * FROM files')), 2)

    def test_21_database_without_indexed_root_is_rebuilt(self):
        with self.store.connect() as db:
            db.execute('INSERT INTO files(path) VALUES(?)', (str(self.owner),))
            db.execute('INSERT INTO files(path) VALUES(?)', (str(self.other),))
        self.store.set_setting('root', str(self.a))  # UI preference is NOT the indexed root.
        self.service.scan(self.a)
        self.assertFalse(self.store.rows('SELECT * FROM files WHERE path=?', (str(self.other),)))

    def test_disk_spelling_recovers_every_component_and_missing_leaf_parent(self):
        folder = self.a / 'MixedFolder'; folder.mkdir()
        file = make_blend(folder / 'CapitalName.blend')
        spelling = DiskSpelling(windows=True)
        self.assertEqual(spelling(str(file).lower()), str(file))
        self.assertEqual(spelling(str(folder).lower() + '/Missing.blend'), str(folder / 'Missing.blend'))
        self.assertEqual(spelling(str(folder).lower() + '/missing.blend'), str(folder / 'missing.blend'))

    def test_probe_corrects_cached_target_and_queue_without_changing_raw(self):
        self.service.scan(self.a)
        self.service.queue(str(self.owner), '//LibraryMixed.blend', self.lib)
        lower = str(self.lib).lower()
        with self.store.connect() as db:
            db.execute('UPDATE links SET target=?,raw=?', (lower, '//librarymixed.blend'))
            db.execute('UPDATE repairs SET new_target=?,old_target=?', (lower, lower))
        with patch('observer.service.DiskSpelling', side_effect=lambda: DiskSpelling(windows=True)):
            self.service.probe_targets()
        link = self.store.rows('SELECT * FROM links')[0]
        self.assertEqual(link['target'], str(self.lib))
        self.assertEqual(link['raw'], '//librarymixed.blend')
        self.assertEqual(self.store.rows('SELECT new_target FROM repairs')[0]['new_target'], str(self.lib))
        with patch('observer.paths.path_key', side_effect=lambda p: canonical(p).lower()):
            self.assertEqual(display_link(link['raw'], link['target'], str(self.owner)), '//LibraryMixed.blend')

    def test_case_only_rename_cache_is_not_permanent(self):
        spelling = DiskSpelling(windows=True)
        self.assertEqual(spelling(str(self.lib).lower()), str(self.lib))
        new = self.a / 'LIBRARYMixed.blend'; self.lib.rename(new)
        self.assertEqual(DiskSpelling(windows=True)(str(self.lib).lower()), str(new))
