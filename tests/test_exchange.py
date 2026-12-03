import csv
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from observer.storage import Store, SCHEMA
from observer.service import Service
from observer.exchange import export_candidates, write_rows, read_rows, import_edits
from observer.paths import canonical
from tests.fixtures import make_blend


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / 'db.sqlite3')
        self.service = Service(self.store)
        self.lib = make_blend(self.root / 'LibMixed.blend')
        self.owner = make_blend(self.root / 'SceneMixed.blend', ['//Missing.blend', str(self.lib)])
        self.service.scan(self.root)

    def export(self):
        with patch('observer.exchange.find_excel', return_value=None):
            path, mode, _ = export_candidates(self.service, self.root / 'exports')
        self.assertEqual(mode, 'csv')
        return Path(path)

    def test_case_and_absolute_candidates(self):
        self.assertIn('SceneMixed', canonical(self.owner))
        rows = self.service.candidates()
        self.assertEqual(len(rows), 2)
        self.assertTrue(any(r['raw'] == str(self.lib) and r['proposed'] == str(self.lib) for r in rows))
        self.service.queue_relative([(str(self.owner), str(self.lib))])
        jobs = self.store.rows('SELECT * FROM repairs')
        self.assertEqual(len(jobs), 2)
        self.service.apply([job['id'] for job in jobs])
        from observer.blend import read_libraries
        self.assertIn( ('//LibMixed.blend', str(self.lib)), read_libraries(self.owner))

    def test_csv_roundtrip_reorder_and_partial_errors(self):
        path = self.export()
        rows = read_rows(path)
        for r in rows:
            if r[2].startswith('//'):
                r[4] = str(self.root / 'StillMissing.blend')
        rows.reverse()
        write_rows(path, rows)
        result = import_edits(self.service, path)
        self.assertIn('добавлено 1', result)
        self.assertIn('ошибок 1', result)
        self.assertEqual(len(self.store.rows('SELECT * FROM repairs')), 2)

    def test_xlsx_roundtrip_no_formula(self):
        path = self.export()
        rows = read_rows(path)
        for r in rows:
            r[4] = str(self.lib)
        xlsx = path.with_suffix('.xlsx')
        write_rows(xlsx, rows)
        self.assertEqual(read_rows(xlsx), rows)
        result = import_edits(self.service, xlsx)
        self.assertIn('добавлено 2', result)

    def test_fallback_when_excel_cannot_start(self):
        with patch('observer.exchange.find_excel', return_value='missing-excel'), patch('observer.exchange.subprocess.Popen', side_effect=FileNotFoundError('not installed')):
            path, mode, message = export_candidates(self.service, self.root / 'exports')
        self.assertEqual(mode, 'csv')
        self.assertTrue(Path(path).exists())
        self.assertIn('недоступен', message)

    def test_excel_launch_arguments(self):
        with patch('observer.exchange.find_excel', return_value='Excel Path.exe'), patch('observer.exchange.subprocess.Popen') as launch:
            path, mode, _ = export_candidates(self.service, self.root / 'exports')
        self.assertEqual(mode, 'excel')
        launch.assert_called_once_with(['Excel Path.exe', path])

    def test_tampered_id_and_duplicates(self):
        before = self.store.rows('SELECT * FROM repairs')
        path = self.export(); rows = read_rows(path)
        rows[0][4] = str(self.lib)
        rows = [rows[0], rows[0]]
        write_rows(path, rows)
        result = import_edits(self.service, path)
        self.assertIn('ошибок 2', result)
        self.assertEqual(self.store.rows('SELECT * FROM repairs'), before)

    def test_changed_service_columns_refused(self):
        before = self.store.rows('SELECT * FROM repairs')
        path = self.export(); rows = read_rows(path)
        for row in rows:
            row[1] = str(self.lib)
            row[4] = str(self.lib)
        write_rows(path, rows)
        self.assertIn('ошибок 2', import_edits(self.service, path))
        self.assertEqual(self.store.rows('SELECT * FROM repairs'), before)

    def test_concurrent_queue_edit_not_overwritten(self):
        path = self.export()
        another = make_blend(self.root / 'Another.blend')
        self.service.queue(str(self.owner), str(self.lib), another)
        result = import_edits(self.service, path)
        self.assertIn('ошибок 1', result)
        self.assertEqual(self.store.rows('SELECT new_target FROM repairs WHERE raw=?', (str(self.lib),))[0]['new_target'], str(another))

    def test_windows_case_identity_keeps_display_spelling(self):
        with patch('observer.storage.path_key', side_effect=lambda s: canonical(s).lower()):
            with self.store.connect() as db:
                # A case-only spelling change is not a second file on Windows.
                db.execute('INSERT INTO files(path) VALUES(?) ON CONFLICT(path) DO UPDATE SET path=excluded.path', (str(self.owner).upper(),))
                count = db.execute('SELECT count(*) FROM files WHERE path=?', (str(self.owner),)).fetchone()[0]
                self.assertEqual(count, 1)
                actual = db.execute('SELECT path FROM files WHERE path=?', (str(self.owner),)).fetchone()[0]
                self.assertEqual(actual, str(self.owner).upper())

    def test_v1_migration_preserves_jobs_and_backup(self):
        legacy_db = self.root / 'v1.sqlite3'
        schema = SCHEMA.split('CREATE TABLE IF NOT EXISTS exchange_rows')[0].replace(' COLLATE PATH', '') + 'PRAGMA user_version=1;'
        with sqlite3.connect(legacy_db) as db:
            db.executescript(schema)
            db.execute('INSERT INTO files VALUES(?,?,?,?)', (str(self.owner), 1, 5, ''))
            db.execute('INSERT INTO links VALUES(?,?,?)', (str(self.owner), '//Missing.blend', str(self.root / 'Missing.blend')))
            db.execute('INSERT INTO repairs(owner,raw,old_target,new_target) VALUES(?,?,?,?)', (str(self.owner), '//Missing.blend', 'missing', str(self.lib)))
        migrated = Store(legacy_db)
        self.assertEqual(migrated.rows('PRAGMA user_version')[0]['user_version'], 2)
        self.assertIsNone(migrated.rows('SELECT mtime_ns FROM files')[0]['mtime_ns'])
        self.assertEqual(len(migrated.rows('SELECT * FROM repairs')), 1)
        self.assertTrue(Path(str(legacy_db) + '.v1.bak').exists())
        with migrated.connect() as db:
            self.assertFalse(list(db.execute('PRAGMA foreign_key_check')))
