import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from observer.storage import Store
from observer.service import Service
from observer import blend
from observer.paths import canonical, resolve, within
from tests.fixtures import make_blend


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / 'project'
        self.project.mkdir()
        self.store = Store(self.root / 'db.sqlite3')
        self.service = Service(self.store)
        self.lib = make_blend(self.project / 'library.blend')
        self.owner = make_blend(self.project / 'scene.blend', ['//library.blend'])

    def scan(self):
        self.service.scan(self.project)

    def jobs(self):
        return self.store.rows('SELECT * FROM repairs')

    def test_direct_roundtrip_unicode_and_gzip(self):
        for compressed in (False, True):
            make_blend(self.owner, ['//library.blend'], compressed)
            target = make_blend(self.project / 'библиотека.blend')
            blend.repair(str(self.owner), {'//library.blend': str(target)})
            self.assertFalse(list(self.project.glob('*.bak')))
            self.assertFalse(list(self.project.glob('.observer-*')))
            self.assertEqual(blend.read_libraries(self.owner), [('//библиотека.blend', str(target))])
            self.assertEqual(self.owner.read_bytes().startswith(b'\x1f\x8b'), compressed)

    def test_save_receives_original_path_without_auxiliary_writes(self):
        original_save = blend.BlendFile.save
        paths = []
        def save(bf, path):
            paths.append(Path(path))
            return original_save(bf, path)
        with patch.object(blend.BlendFile, 'save', save), patch('os.fsync', side_effect=AssertionError('Unexpected fsync')), patch('tempfile.mkstemp', side_effect=AssertionError('Unexpected temporary file')), patch('shutil.copy2', side_effect=AssertionError('Unexpected backup')), patch('os.replace', side_effect=AssertionError('Unexpected replace')):
            blend.repair(str(self.owner), {'//library.blend': str(self.lib)})
        self.assertEqual(paths, [self.owner])

    def test_partial_direct_write_keeps_failed_job(self):
        self.scan()
        self.service.queue(str(self.owner), '//library.blend', self.lib)
        def partial_write(bf, path):
            Path(path).write_bytes(b'partial')
            raise OSError('write interrupted')
        with patch.object(blend.BlendFile, 'save', partial_write):
            self.service.apply([r['id'] for r in self.jobs()])
        self.assertEqual(self.owner.read_bytes(), b'partial')
        self.assertIn('write interrupted', self.jobs()[0]['error'])
        self.assertFalse(list(self.project.glob('*.bak')))

    def test_scan_incremental_and_no_duplicate_edges(self):
        self.scan()
        with patch('observer.blend.read_libraries', side_effect=AssertionError('Should skip')):
            self.scan()
        self.assertEqual(len(self.store.rows('SELECT * FROM links')), 1)

    def test_failed_read_keeps_last_links_and_retries(self):
        self.scan()
        self.owner.write_bytes(b'corrupt')
        self.scan()
        self.assertEqual(len(self.store.rows('SELECT * FROM links')), 1)
        self.assertTrue(self.store.rows('SELECT error FROM files WHERE path=?', (str(self.owner),))[0]['error'])
        make_blend(self.owner, ['//library.blend'])
        self.scan()
        self.assertFalse(self.store.rows('SELECT error FROM files WHERE path=?', (str(self.owner),))[0]['error'])

    def test_rename_chain_and_apply(self):
        self.scan()
        second = self.project / 'second.blend'
        third = self.project / 'third.blend'
        self.lib.rename(second)
        self.service.moved(self.lib, second)
        second.rename(third)
        self.service.moved(second, third)
        self.scan()
        self.assertEqual(self.jobs()[0]['new_target'], str(third))
        self.service.apply([j['id'] for j in self.jobs()])
        self.assertFalse(self.jobs())
        self.assertEqual(blend.read_libraries(self.owner)[0][1], str(third))

    def test_owner_move_rebases_relative_path(self):
        self.scan()
        folder = self.project / 'sub'; folder.mkdir()
        new_owner = folder / 'scene.blend'
        self.owner.rename(new_owner)
        self.service.moved(self.owner, new_owner)
        self.scan()
        self.service.apply([j['id'] for j in self.jobs()])
        self.assertEqual(blend.read_libraries(new_owner), [('//../library.blend', str(self.lib))])

    def test_folder_move(self):
        self.scan()
        sub = self.project / 'original'
        sub.mkdir()
        self.owner.rename(sub / self.owner.name)
        self.lib.rename(sub / self.lib.name)
        self.scan()
        new = self.project / 'moved'
        sub.rename(new)
        self.service.moved(sub, new, True)
        self.service.scan(self.project)
        self.service.apply([j['id'] for j in self.jobs()])
        self.assertFalse(self.jobs())
        self.assertEqual(blend.read_libraries(new / 'scene.blend')[0][1], str(new / 'library.blend'))

    def test_failed_write_keeps_queue_and_original(self):
        self.scan()
        new = make_blend(self.project / 'new.blend')
        self.service.queue(str(self.owner), '//library.blend', new)
        original = self.owner.read_bytes()
        with patch.object(blend.BlendFile, 'save', side_effect=PermissionError('locked')):
            self.service.apply([j['id'] for j in self.jobs()])
        self.assertIn('locked', self.jobs()[0]['error'])
        self.assertEqual(self.owner.read_bytes(), original)
        self.assertFalse(list(self.project.glob('.observer-*')))

    def test_missing_destination_keeps_queue(self):
        self.scan()
        new = make_blend(self.project / 'new.blend')
        self.service.queue(str(self.owner), '//library.blend', new)
        new.unlink()
        self.service.apply([j['id'] for j in self.jobs()])
        self.assertTrue(self.jobs()[0]['error'])

    def test_stale_raw_path_refused(self):
        target = make_blend(self.project / 'new.blend')
        with self.assertRaises(ValueError):
            blend.repair(str(self.owner), {'//wrong.blend': str(target)})

    def test_deleted_owner_edges_removed(self):
        self.scan(); self.owner.unlink(); self.scan()
        self.assertFalse(self.store.rows('SELECT * FROM links'))

    def test_cancel_does_not_prune(self):
        self.scan(); self.owner.unlink()
        self.service.scan(self.project, cancelled=lambda: True)
        self.assertEqual(len(self.store.rows('SELECT * FROM links')), 1)

    def test_unsupported_version_is_visible(self):
        make_blend(self.owner, version=b'420')
        self.scan()
        self.assertTrue(self.store.rows('SELECT error FROM files WHERE path=?', (str(self.owner),))[0]['error'])

    def test_persistence(self):
        self.scan()
        self.service.queue(str(self.owner), '//library.blend', self.lib)
        other = Store(self.root / 'db.sqlite3')
        self.assertEqual(len(other.rows('SELECT * FROM repairs')), 1)

    def test_sibling_not_in_root(self):
        self.assertFalse(within(str(self.project) + 'other/a.blend', self.project))

    def test_source_changed_before_direct_write_is_refused(self):
        original = self.owner.read_bytes()
        stamp = blend.fingerprint(self.owner)
        with patch('observer.blend.fingerprint', side_effect=[stamp, (0, 0)]):
            with self.assertRaises(RuntimeError):
                blend.repair(str(self.owner), {'//library.blend': str(self.lib)})
        self.assertEqual(self.owner.read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
