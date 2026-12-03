"""SQLite owns the index, repair queue, preferences and operation journal."""
import sqlite3
import threading
from collections import deque
from datetime import datetime
from contextlib import contextmanager
from pathlib import Path
from .paths import path_key

SCHEMA = '''
CREATE TABLE IF NOT EXISTS files(
 path TEXT COLLATE PATH PRIMARY KEY, mtime_ns INTEGER, size INTEGER, error TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS links(
 owner TEXT COLLATE PATH NOT NULL REFERENCES files(path) ON DELETE CASCADE ON UPDATE CASCADE,
 raw TEXT NOT NULL, target TEXT COLLATE PATH NOT NULL, PRIMARY KEY(owner,raw));
CREATE INDEX IF NOT EXISTS links_target ON links(target);
CREATE TABLE IF NOT EXISTS target_status(target TEXT COLLATE PATH PRIMARY KEY, available INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS repairs(
 id INTEGER PRIMARY KEY, owner TEXT COLLATE PATH NOT NULL, raw TEXT NOT NULL,
 old_target TEXT COLLATE PATH NOT NULL, new_target TEXT COLLATE PATH NOT NULL,
 error TEXT NOT NULL DEFAULT '', UNIQUE(owner,raw));
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
DROP TABLE IF EXISTS journal;
CREATE TABLE IF NOT EXISTS exchange_rows(
 token TEXT PRIMARY KEY, owner TEXT NOT NULL, raw TEXT NOT NULL,
 target TEXT NOT NULL, initial_new TEXT NOT NULL, reason TEXT NOT NULL);
PRAGMA user_version=2;
'''


class Store:
    def __init__(self, path):
        self.path = str(path)
        self._journal = deque(maxlen=1000)
        self._log_lock = threading.Lock()
        self._log_id = 0
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0, 1, 2):
                raise RuntimeError(f'Неподдерживаемая версия базы: {version}')
            if version == 1:
                # Preserve the old database before the one-time schema migration.
                backup = sqlite3.connect(self.path + '.v1.bak')
                try:
                    db.backup(backup)
                finally:
                    backup.close()
                snapshots = {name: [tuple(r) for r in db.execute('SELECT * FROM ' + name)]
                             for name in ('files', 'links', 'repairs', 'target_status')}
                db.execute('PRAGMA foreign_keys=OFF')
                statements = ['BEGIN IMMEDIATE', 'DROP TABLE links', 'DROP TABLE files',
                              'DROP TABLE repairs', 'DROP TABLE target_status']
                try:
                    db.executescript(';'.join(statements) + ';' + SCHEMA)
                    for name, rows in snapshots.items():
                        if rows:
                            marks = ','.join('?' for _ in rows[0])
                            db.executemany(f'INSERT INTO {name} VALUES({marks})', rows)
                    # Force a reread so original library spelling can be recovered.
                    db.execute('UPDATE files SET mtime_ns=NULL')
                    db.commit()
                except Exception:
                    db.rollback()
                    raise
                finally:
                    db.execute('PRAGMA foreign_keys=ON')
            else:
                db.executescript(SCHEMA)
            db.execute('DELETE FROM exchange_rows')
            db.execute("DELETE FROM settings WHERE key='exchange_path'")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.create_collation('PATH', lambda a, b: (path_key(a) > path_key(b)) - (path_key(a) < path_key(b)))
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        try:
            with db:
                yield db
        finally:
            db.close()

    def rows(self, sql, params=()):
        with self.connect() as db:
            return [dict(r) for r in db.execute(sql, params)]

    def setting(self, key, default=''):
        rows = self.rows('SELECT value FROM settings WHERE key=?', (key,))
        return rows[0]['value'] if rows else default

    def set_setting(self, key, value):
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', (key, str(value)))

    def log(self, level, message):
        with self._log_lock:
            self._log_id += 1
            self._journal.append(dict(id=self._log_id, time=datetime.now().strftime('%H:%M:%S.%f')[:-3], level=level, message=message))

    def journal(self):
        with self._log_lock:
            return [dict(row) for row in reversed(self._journal)]

    def clear_journal(self):
        with self._log_lock:
            self._journal.clear()

