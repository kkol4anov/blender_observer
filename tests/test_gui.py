import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import tempfile
import time
import unittest
from pathlib import Path
from PySide6.QtWidgets import QApplication
from observer.gui import Window
from tests.fixtures import make_blend


class GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_worker_tables_filter_shutdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_blend(root / 'scene.blend', ['//missing.blend'])
            window = Window(root / 'index.sqlite3')
            window.root.setText(str(root))
            window.show()
            window.scan()
            deadline = time.monotonic() + 10
            while window.thread and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(.01)
            self.assertIsNone(window.thread)
            self.assertEqual(window.files.rowCount(), 1)
            window.files.selectRow(0)
            window.show_all_links()
            window.search.setText('missing')
            self.assertFalse(window.links.isRowHidden(0))
            self.assertIn('Не найдена', window.links.item(0, 3).text())
            # Journal refresh is independent of the running operation.
            window.store.log('INFO', 'Запись во время работы')
            previous_thread = window.thread
            window.thread = object()
            window.tick()
            window.thread = previous_thread
            self.assertIn('Запись во время работы', window.journal.item(0, 2).text())
            # Single-line middle elision retains the complete model value.
            window.links.setColumnWidth(0, 90)
            self.app.processEvents()
            from PySide6.QtCore import Qt
            self.assertEqual(window.links.rowHeight(0), 28)
            self.assertFalse(window.links.wordWrap())
            self.assertEqual(window.links.textElideMode(), Qt.TextElideMode.ElideMiddle)
            window.links.setCurrentCell(0, 0)
            self.assertEqual(window.cell_details.toPlainText(), str(root / 'scene.blend'))
            self.assertFalse(hasattr(window, 'import_button'))
            window.grab()  # Exercise delegate paint, not only data models.
            window.close()
            self.app.processEvents()

    def test_selection_reset_and_apply_all_button(self):
        from unittest.mock import patch
        from PySide6.QtWidgets import QMessageBox
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_blend(root / 'A.blend', ['//MissingA.blend'])
            make_blend(root / 'B.blend', ['//MissingB.blend'])
            window = Window(root / 'db.sqlite3')
            window.service.scan(root)
            window.refresh()
            self.assertEqual(window.links.rowCount(), 2)
            window.files.selectRow(0)
            self.assertEqual(window.links.rowCount(), 1)
            window.files.clearSelection()
            self.assertEqual(window.links.rowCount(), 2)
            self.assertIsNone(window.links_owner)
            self.assertEqual(window.repairs.rowCount(), 2)
            self.assertEqual(window.apply_button.text(), 'Применить исправления')
            self.assertFalse(hasattr(window, 'load_edits_button'))
            with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes), patch.object(window, 'launch') as launch, patch.object(window.service, 'apply') as apply:
                window.apply_selected()
                launch.call_args.args[0](lambda _: None, lambda: False)
                self.assertIsNone(apply.call_args.args[0])
            window.close()
