import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from observer.storage import Store
from observer.service import Service
from observer.exchange import TemporaryEdits, export_candidates, read_rows, write_rows
from tests.fixtures import make_blend


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'db.sqlite3')
        self.service = Service(self.store)
        self.lib = make_blend(self.root / 'Lib.blend')
        self.owner = make_blend(self.root / 'Owner.blend', [str(self.lib), '//Missing.blend'])
        self.service.scan(self.root)

    def test_candidates_automatic_ready_only_apply(self):
        jobs = self.store.rows('SELECT * FROM repairs')
        self.assertEqual(len(jobs), 2)
        self.assertEqual(sum(bool(j['new_target']) for j in jobs), 1)
        result = self.service.apply()
        self.assertIn('Исправлено ссылок: 1', result)
        self.assertIn('не готово: 1', result)
        remaining = self.store.rows('SELECT * FROM repairs')
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]['raw'], '//Missing.blend')

    def test_log_memory_milliseconds_and_new_session(self):
        self.store.log('INFO', 'example')
        self.assertRegex(self.store.journal()[0]['time'], r'^\d{2}:\d{2}:\d{2}\.\d{3}$')
        self.assertFalse(self.store.rows("SELECT name FROM sqlite_master WHERE type='table' AND name='journal'"))
        other = Store(self.root / 'db.sqlite3')
        self.assertEqual(other.journal(), [])

    def test_log_bound(self):
        for i in range(1100):
            self.store.log('INFO', str(i))
        self.assertEqual(len(self.store.journal()), 1000)
        self.assertEqual(self.store.journal()[0]['message'], '1099')

    def test_temporary_roundtrip_repeated_saves_and_cleanup(self):
        edits = TemporaryEdits(self.service)
        self.addCleanup(edits.close)
        with patch('observer.exchange.find_excel', return_value=None):
            path, _, _ = export_candidates(self.service, edits.directory, on_created=edits.watch)
        self.assertNotEqual(Path(path).parent, self.root)
        self.assertEqual(edits.due(force=True), [])
        rows = read_rows(path)
        missing = next(row for row in rows if row[2] == '//Missing.blend')
        missing[4] = str(self.lib)
        write_rows(path, rows)
        self.assertEqual(edits.due(), [])  # Debounce first observation.
        edits.process(edits.due(force=True))
        self.assertEqual(self.store.rows('SELECT new_target FROM repairs WHERE raw=?', ('//Missing.blend',))[0]['new_target'], str(self.lib))
        other = make_blend(self.root / 'Other.blend')
        missing[4] = str(other)
        write_rows(path, rows)
        edits.process(edits.due(force=True))
        self.assertEqual(self.store.rows('SELECT new_target FROM repairs WHERE raw=?', ('//Missing.blend',))[0]['new_target'], str(other))
        self.assertEqual(edits.due(force=True), [])
        directory = edits.directory
        edits.close()
        self.assertFalse(directory.exists())

    def test_locked_edit_retried_without_losing_change(self):
        edits = TemporaryEdits(self.service)
        self.addCleanup(edits.close)
        with patch('observer.exchange.find_excel', return_value=None):
            path, _, _ = export_candidates(self.service, edits.directory, on_created=edits.watch)
        rows = read_rows(path)
        next(row for row in rows if row[2] == '//Missing.blend')[4] = str(self.lib)
        write_rows(path, rows)
        with patch('observer.exchange.read_rows', side_effect=PermissionError('locked')):
            edits.process(edits.due(force=True))
        self.assertTrue(edits.due(force=True))
        edits.process(edits.due(force=True))
        self.assertFalse(edits.due(force=True))
