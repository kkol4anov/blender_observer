import os
import time
from collections import defaultdict
from . import blend
from .paths import canonical, fingerprint, within, path_key, relative, DiskSpelling


class Service:
    def __init__(self, store):
        self.store = store

    def select_scan_root(self, root):
        """A successful start of a new root invalidates all previous project data."""
        previous = self.store.setting('indexed_root')
        if previous and path_key(previous) == path_key(root):
            return
        with self.store.connect() as db:
            for table in ('exchange_rows', 'repairs', 'links', 'target_status', 'files'):
                db.execute('DELETE FROM ' + table)
            db.execute("DELETE FROM settings WHERE key='exchange_path'")
            db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', ('indexed_root', root))
        self.store.clear_journal()
        self.store.log('INFO', f'Активный корень: {root}. Данные прежних корней очищены.')

    def refresh_spelling(self, cancelled=lambda: False):
        spelling = DiskSpelling()
        # Refresh even cached files: old lowercase rows and case-only renames need no byte change.
        for row in self.store.rows('SELECT path FROM files'):
            if cancelled():
                return
            old, new = row['path'], spelling(row['path'])
            if old != new:
                with self.store.connect() as db:
                    db.execute('UPDATE files SET path=? WHERE path=?', (new, old))
                    db.execute('UPDATE links SET owner=? WHERE owner=?', (new, old))
        for table, fields in (('links', ('target',)), ('repairs', ('owner', 'old_target', 'new_target'))):
            for row in self.store.rows('SELECT rowid AS record_id,* FROM ' + table):
                if cancelled():
                    return
                changed = {field: spelling(row[field]) for field in fields if row[field]}
                changed = {field: value for field, value in changed.items() if value != row[field]}
                if changed:
                    with self.store.connect() as db:
                        db.execute('UPDATE ' + table + ' SET ' + ','.join(f'{f}=?' for f in changed) + ' WHERE rowid=?', (*changed.values(), row['record_id']))

    def probe_targets(self, cancelled=lambda: False):
        # Filesystem probes run in worker, once per unique library (important on SMB).
        self.refresh_spelling(cancelled)
        results = []
        for row in self.store.rows('SELECT DISTINCT target FROM links'):
            if cancelled():
                break
            results.append((row['target'], int(os.path.isfile(row['target']))))
        with self.store.connect() as db:
            db.executemany('INSERT OR REPLACE INTO target_status VALUES(?,?)', results)
        self.sync_candidates()

    def sync_candidates(self):
        candidates = self.candidates()
        with self.store.connect() as db:
            for row in candidates:
                reason = row['reason'] if row['proposed'] else row['reason'] + '; укажите новый путь'
                db.execute('INSERT OR IGNORE INTO repairs(owner,raw,old_target,new_target,error) VALUES(?,?,?,?,?)',
                           (row['owner'], row['raw'], row['target'], row['proposed'], reason))

    def scan(self, root, progress=lambda text: None, cancelled=lambda: False, force=False):
        root = DiskSpelling()(root)
        if not os.path.isdir(root):
            raise FileNotFoundError(root)
        if cancelled():
            return 'Индексация отменена до запуска; база не изменена.'
        # Check that the selected root can actually be listed before clearing old data.
        with os.scandir(root):
            pass
        self.select_scan_root(root)
        seen, directories, complete = set(), [root], True
        processed = skipped = errors = 0
        self.store.log('INFO', f'Начата индексация: {root}')
        last_log = time.monotonic()
        cached = {path_key(r['path']): r for r in self.store.rows('SELECT * FROM files')}
        while directories:
            if cancelled():
                complete = False
                break
            directory = directories.pop()
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        if cancelled():
                            complete = False
                            break
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            directories.append(entry.path)
                        elif entry.name.lower().endswith('.blend') and entry.is_file():
                            path = canonical(entry.path)
                            seen.add(path_key(path))
                            try:
                                stamp = fingerprint(path)
                                old = cached.get(path_key(path))
                                if not force and old and old['path'] == path and not old['error'] and stamp == (old['mtime_ns'], old['size']):
                                    skipped += 1
                                    if time.monotonic() - last_log >= 1:
                                        self.store.log('INFO', f'Проверено {processed + skipped} файлов; без изменений: {skipped}')
                                        progress(f'Проверено: {processed + skipped}; без изменений: {skipped}')
                                        last_log = time.monotonic()
                                    continue
                                libs = blend.read_libraries(path)
                                if fingerprint(path) != stamp:
                                    raise RuntimeError('Файл меняется во время чтения; будет повторён')
                                with self.store.connect() as db:
                                    db.execute('INSERT INTO files VALUES(?,?,?,?) ON CONFLICT(path) DO UPDATE SET path=excluded.path,mtime_ns=excluded.mtime_ns,size=excluded.size,error=excluded.error', (path, *stamp, ''))
                                    db.execute('UPDATE repairs SET owner=? WHERE owner=?', (path, path))
                                    db.execute('DELETE FROM links WHERE owner=?', (path,))
                                    db.executemany('INSERT OR IGNORE INTO links VALUES(?,?,?)', ((path, raw, target) for raw, target in libs))
                                processed += 1
                                self.store.log('INFO', f'Проиндексирован: {path}; библиотек: {len(libs)}')
                            except Exception as exc:
                                errors += 1
                                with self.store.connect() as db:
                                    db.execute('INSERT INTO files(path,error) VALUES(?,?) ON CONFLICT(path) DO UPDATE SET error=excluded.error', (path, str(exc)))
                                self.store.log('ERROR', f'{path}: {exc}')
                            progress(f'Прочитано: {processed}; без изменений: {skipped}; ошибок: {errors}')
            except OSError as exc:
                complete = False
                self.store.log('ERROR', f'Не удалось прочитать каталог {directory}: {exc}')
        if complete:
            with self.store.connect() as db:
                for old_file in cached.values():
                    path = old_file['path']
                    if within(path, root) and path_key(path) not in seen:
                        db.execute('DELETE FROM files WHERE path=?', (path,))
                # Repair rows survive disappearance: no silently lost failed jobs.
        self.probe_targets(cancelled)
        message = f'Индексация {"завершена" if complete else "неполная/остановлена"}: прочитано {processed}, пропущено {skipped}, ошибок {errors}'
        self.store.log('INFO', message)
        return message

    def moved(self, old, new, directory=False):
        old, new = canonical(old), canonical(new)
        if old == new:
            return
        def remap(path):
            if path_key(path) == path_key(old) or (directory and within(path, old)):
                return canonical(new + path[len(old):])
            return path
        with self.store.connect() as db:
            # A save may be an atomic replacement (.blend1/temp -> existing .blend).
            # Only indexed origins participate; never infer a move from matching basenames.
            files = list(db.execute('SELECT path FROM files'))
            links = list(db.execute('SELECT * FROM links'))
            jobs = {(r['owner'], r['raw']): dict(r) for r in db.execute('SELECT * FROM repairs')}
            mapped = [(r['path'], remap(r['path'])) for r in files if remap(r['path']) != r['path']]
            for src, dest in mapped:
                if path_key(src) != path_key(dest) and db.execute('SELECT 1 FROM files WHERE path=?', (dest,)).fetchone():
                    raise ValueError(f'Конфликт перемещения: в индексе уже существует {dest}')
            # Preserve raw links of a moved owner: they now resolve from a different folder.
            for link in links:
                owner, raw, target = link['owner'], link['raw'], link['target']
                job = jobs.get((owner, raw))
                wanted = remap(job['new_target'] if job and job['new_target'] else target)
                moved_owner = remap(owner)
                if wanted != target or moved_owner != owner or job:
                    db.execute('INSERT INTO repairs(owner,raw,old_target,new_target) VALUES(?,?,?,?) ON CONFLICT(owner,raw) DO UPDATE SET new_target=excluded.new_target,error=\'\'',
                               (owner, raw, job['old_target'] if job else target, wanted))
            # Jobs can outlive a failed scan or deleted owner.
            for job in jobs.values():
                if job['new_target']:
                    db.execute('UPDATE repairs SET new_target=?,error=\'\' WHERE id=?', (remap(job['new_target']), job['id']))
            for src, dest in mapped:
                db.execute('UPDATE files SET path=?,mtime_ns=NULL WHERE path=?', (dest, src))
            for row in list(db.execute('SELECT id,owner FROM repairs')):
                db.execute('UPDATE repairs SET owner=? WHERE id=?', (remap(row['owner']), row['id']))
        self.store.log('INFO', f'Перемещение: {old} → {new}')

    def queue(self, owner, raw, target):
        target = DiskSpelling()(target)
        if not os.path.isfile(target) or not target.lower().endswith('.blend'):
            raise ValueError('Выберите существующий файл .blend')
        with self.store.connect() as db:
            row = db.execute('SELECT l.target,f.mtime_ns,f.error FROM links l JOIN files f ON f.path=l.owner WHERE l.owner=? AND l.raw=?', (owner, raw)).fetchone()
            if not row or row['mtime_ns'] is None or row['error']:
                raise ValueError('Сначала успешно проиндексируйте файл')
            db.execute('INSERT INTO repairs(owner,raw,old_target,new_target) VALUES(?,?,?,?) ON CONFLICT(owner,raw) DO UPDATE SET new_target=excluded.new_target,error=\'\'', (owner, raw, row['target'], target))

    def candidates(self):
        rows = self.store.rows('SELECT l.*,s.available,r.new_target FROM links l '
            'LEFT JOIN target_status s ON s.target=l.target '
            'LEFT JOIN repairs r ON r.owner=l.owner AND r.raw=l.raw ORDER BY l.owner,l.raw')
        result = []
        for row in rows:
            reasons = []
            if row['available'] == 0:
                reasons.append('Не найдена / недоступна')
            if not row['raw'].startswith('//'):
                reasons.append('Абсолютный путь')
            if reasons:
                row['reason'] = '; '.join(reasons)
                row['proposed'] = row['new_target'] or (row['target'] if row['available'] == 1 else '')
                result.append(row)
        return result

    def queue_relative(self, pairs):
        count = 0
        for owner, raw in pairs:
            if raw.startswith('//'):
                continue
            rows = self.store.rows('SELECT target FROM links WHERE owner=? AND raw=?', (owner, raw))
            if not rows:
                continue
            target = rows[0]['target']
            if not relative(target, owner).startswith('//'):
                self.store.log('WARNING', f'Относительный путь между разными дисками невозможен: {owner} → {target}')
                continue
            try:
                self.queue(owner, raw, target)
                count += 1
            except Exception as exc:
                self.store.log('ERROR', f'{owner}: {exc}')
        return f'Добавлено заданий для относительных путей: {count}. Подробности в журнале.'

    def apply(self, ids=None, progress=lambda text: None, cancelled=lambda: False):
        selected = set(ids) if ids is not None else None
        groups = defaultdict(list)
        skipped = 0
        for row in self.store.rows('SELECT * FROM repairs ORDER BY id'):
            if selected is not None and row['id'] not in selected:
                continue
            reason = ''
            if not row['owner'] or not row['raw'] or not row['new_target']:
                reason = 'Не заполнены все данные; укажите новый путь'
            elif not os.path.isfile(row['owner']) or not os.path.isfile(row['new_target']):
                reason = 'Файл-владелец или новая библиотека недоступны'
            elif not row['new_target'].lower().endswith('.blend'):
                reason = 'Новая библиотека должна быть файлом .blend'
            elif not row['raw'].startswith('//') and path_key(row['old_target']) == path_key(row['new_target']) and not relative(row['new_target'], row['owner']).startswith('//'):
                reason = 'Относительный путь между разными дисками невозможен'
            if reason:
                skipped += 1
                with self.store.connect() as db:
                    db.execute('UPDATE repairs SET error=? WHERE id=?', (reason, row['id']))
                continue
            groups[row['owner']].append(row)
        success = failed = 0
        for owner, jobs in groups.items():
            if cancelled():
                break
            try:
                progress(f'Исправление: {owner}')
                self.store.log('INFO', f'Исправление: {owner}')
                blend.repair(owner, {j['raw']: j['new_target'] for j in jobs})
                # Log direct-write success before updating the index.
                self.store.log('INFO', f'Файл записан напрямую: {owner}')
                libs, stamp = blend.read_libraries(owner), fingerprint(owner)
                with self.store.connect() as db:
                    db.execute('INSERT INTO files VALUES(?,?,?,?) ON CONFLICT(path) DO UPDATE SET path=excluded.path,mtime_ns=excluded.mtime_ns,size=excluded.size,error=excluded.error', (owner, *stamp, ''))
                    db.execute('DELETE FROM links WHERE owner=?', (owner,))
                    db.executemany('INSERT OR IGNORE INTO links VALUES(?,?,?)', ((owner, raw, target) for raw, target in libs))
                    db.executemany('DELETE FROM repairs WHERE id=?', ((j['id'],) for j in jobs))
                success += len(jobs)
            except Exception as exc:
                failed += len(jobs)
                with self.store.connect() as db:
                    db.executemany('UPDATE repairs SET error=? WHERE id=?', ((str(exc), j['id']) for j in jobs))
                self.store.log('ERROR', f'{owner}: {exc}')
        self.probe_targets(cancelled)
        return f'Исправлено ссылок: {success}; ошибок: {failed}; не готово: {skipped}. Необработанные задания сохранены.'
