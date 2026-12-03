import tempfile
import time
import unittest
from pathlib import Path
from observer.monitor import Monitor


class MonitorTests(unittest.TestCase):
    def test_native_move_is_received(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'old.blend'
            path.write_bytes(b'test')
            monitor = Monitor()
            monitor.start(tmp)
            try:
                path.rename(Path(tmp) / 'new.blend')
                events = []
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    events.extend(monitor.drain())
                    if any(e[0] == 'moved' for e in events):
                        break
                    time.sleep(.05)
                self.assertTrue(any(e[0] == 'moved' and e[1] == str(path) for e in events))
            finally:
                monitor.stop()
            self.assertIsNone(monitor.observer)
