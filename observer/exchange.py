"""External edit round trip. SQLite tokens bind rows to exported, immutable links."""
import csv
import os
import shutil
import subprocess
import uuid
import tempfile
import time
import hashlib
from collections import Counter
from pathlib import Path
from .paths import canonical, resolve, path_key

HEADERS = ('ID строки', 'Файл-владелец', 'Путь в .blend', 'Прежняя библиотека', 'Новый путь', 'Причина')


def find_excel():
    if os.name != 'nt':
        return None
    import winreg
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, r'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\excel.exe', 0, winreg.KEY_READ | view) as key:
                    path = os.path.expandvars(winreg.QueryValue(key, None)).strip('"')
                    if os.path.isfile(path):
                        return path
            except OSError:
                pass
    return shutil.which('excel.exe')


def csv_text(value):
    # Keep paths literal when a CSV is opened in a spreadsheet application.
    return "'" + value if value.startswith(('=', '+', '-', '@', '\t', '\r', "'")) else value


def write_rows(path, rows):
    path = Path(path)
    if path.suffix.lower() == '.csv':
        with path.open('w', encoding='utf-8-sig', newline='') as file:
            writer = csv.writer(file, delimiter=';')
            writer.writerow(HEADERS)
            writer.writerows([[csv_text(str(v)) for v in row] for row in rows])
    else:
        # Runtime dependency of the Windows application, not an authoring tool dependency.
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
        book = Workbook()
        sheet = book.active
        sheet.title = 'Пути'
        for i, values in enumerate([HEADERS, *rows], 1):
            for j, value in enumerate(values, 1):
                cell = sheet.cell(i, j, str(value))
                cell.data_type = 's'
                cell.number_format = '@'
                cell.alignment = Alignment(vertical='top', wrap_text=True)
                if i == 1:
                    cell.font = Font(bold=True, color='FFFFFF')
                    cell.fill = PatternFill('solid', fgColor='264653')
                elif j == 5:
                    cell.fill = PatternFill('solid', fgColor='E5F2E1')
        for j, width in enumerate((14, 55, 45, 55, 55, 30), 1):
            sheet.column_dimensions[get_column_letter(j)].width = width
        sheet.freeze_panes = 'E2'
        sheet.auto_filter.ref = sheet.dimensions
        sheet.row_dimensions[1].height = 30
        book.save(path)
        book.close()


def read_rows(path):
    path = Path(path)
    if path.suffix.lower() == '.csv':
        raw = path.read_bytes()
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            text = raw.decode('cp1251')
        import io
        first = text.splitlines()[0] if text else ''
        delimiter = ';' if ';' in first else ',' if ',' in first else '\t'
        rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
        for row in rows[1:]:
            for i, value in enumerate(row):
                if value.startswith("'") and value[1:].startswith(('=', '+', '-', '@', '\t', '\r', "'")):
                    row[i] = value[1:]
    elif path.suffix.lower() == '.xlsx':
        from openpyxl import load_workbook
        book = load_workbook(path, read_only=True, data_only=False)
        try:
            if 'Пути' not in book.sheetnames:
                raise ValueError('Не найден лист «Пути»')
            rows = []
            for row in book['Пути'].iter_rows():
                if any(c.data_type == 'f' for c in row):
                    raise ValueError('Формулы в файле путей не поддерживаются. Вставьте результаты как текст.')
                rows.append(['' if c.value is None else str(c.value) for c in row])
        finally:
            book.close()
    else:
        raise ValueError('Поддерживаются .xlsx и .csv')
    if not rows or tuple(rows[0][:6]) != HEADERS:
        raise ValueError('Заголовки изменены или выбран другой файл')
    return rows[1:]


def export_candidates(service, directory, progress=lambda s: None, cancelled=lambda: False, on_created=lambda p: None):
    service.probe_targets(cancelled)
    if cancelled():
        raise RuntimeError('Экспорт отменён')
    candidates = service.candidates()
    if not candidates:
        return '', '', 'Ненайденных и абсолютных путей нет.'
    rows = []
    with service.store.connect() as db:
        for r in candidates:
            token = uuid.uuid4().hex
            values = (token, r['owner'], r['raw'], r['target'], r['proposed'], r['reason'])
            db.execute('INSERT INTO exchange_rows VALUES(?,?,?,?,?,?)', values)
            rows.append(values)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    stem = directory / ('library_paths_' + uuid.uuid4().hex[:12])
    excel = find_excel()
    reason = ''
    if excel:
        path = stem.with_suffix('.xlsx')
        try:
            write_rows(path, rows)
            on_created(path)
            subprocess.Popen([excel, str(path)])
            service.store.log('INFO', f'Открыт Excel: {path}; строк: {len(rows)}')
            return str(path), 'excel', f'Открыт временный XLSX: {path}. Сохраните — правки загрузятся автоматически.'
        except (OSError, ImportError) as exc:
            reason = f'Excel/XLSX недоступен ({exc}). '
    path = stem.with_suffix('.csv')
    write_rows(path, rows)
    on_created(path)
    service.store.log('INFO', f'{reason}Подготовлен CSV: {path}; строк: {len(rows)}')
    return str(path), 'csv', f'{reason}Временный CSV: {path}. Сохраните — правки загрузятся автоматически.'


def import_edits(service, path, progress=lambda s: None, cancelled=lambda: False, rows=None):
    rows = read_rows(path) if rows is None else rows
    counts = Counter(row[0] for row in rows if row)
    added = skipped = errors = 0
    for number, row in enumerate(rows, 2):
        if cancelled():
            break
        if not any(row):
            continue
        try:
            if len(row) < 6 or any(row[6:]):
                raise ValueError('Ожидаются шесть колонок')
            token, owner, raw, old, new, reason = row[:6]
            if counts[token] > 1:
                raise ValueError('Повторяющийся ID строки')
            saved = service.store.rows('SELECT * FROM exchange_rows WHERE token=?', (token,))
            if not saved:
                raise ValueError('Строка не принадлежит экспорту этой базы')
            saved = saved[0]
            if (owner, raw, old, reason) != (saved['owner'], saved['raw'], saved['target'], saved['reason']):
                raise ValueError('Изменены служебные колонки; редактируйте только «Новый путь»')
            if not new.strip():
                skipped += 1
                continue
            current = service.store.rows('SELECT target FROM links WHERE owner=? AND raw=?', (owner, raw))
            if not current or path_key(current[0]['target']) != path_key(old):
                raise ValueError('Связь изменилась после экспорта; выгрузите новый файл')
            target = resolve(new.strip(), owner)
            queued = service.store.rows('SELECT new_target FROM repairs WHERE owner=? AND raw=?', (owner, raw))
            if queued and queued[0]['new_target'] not in (saved['initial_new'], target):
                raise ValueError('Задание изменено после экспорта; выгрузите новый файл')
            service.queue(owner, raw, target)
            with service.store.connect() as db:
                db.execute('UPDATE exchange_rows SET initial_new=? WHERE token=?', (target, token))
            added += 1
        except Exception as exc:
            errors += 1
            service.store.log('ERROR', f'{Path(path).name}, строка {number}: {exc}')
        progress(f'Загрузка правок: строка {number}; добавлено {added}; ошибок {errors}')
    message = f'Загрузка правок: добавлено {added}; пустых пропущено {skipped}; ошибок {errors}. Файлы .blend ещё не изменены.'
    service.store.log('INFO', message)
    return message


class TemporaryEdits:
    """Session-scoped files. Debounce Excel atomic saves and retry temporarily locked files."""
    def __init__(self, service):
        self.service = service
        self.temp = tempfile.TemporaryDirectory(prefix='BlenderObserver-edit-')
        self.directory = Path(self.temp.name)
        self.files = {}

    @staticmethod
    def stamp(path):
        stat = Path(path).stat()
        return stat.st_mtime_ns, stat.st_size

    def watch(self, path):
        path = str(path)
        self.files[path] = dict(accepted=self.stamp(path), observed=self.stamp(path), since=time.monotonic(),
                                digest=hashlib.sha256(Path(path).read_bytes()).digest(), failures=0)

    def due(self, force=False):
        ready = []
        now = time.monotonic()
        for path, state in self.files.items():
            try:
                stamp = self.stamp(path)
            except OSError:
                continue  # Excel may temporarily remove a file while replacing it.
            if stamp == state['accepted']:
                continue
            if stamp != state['observed']:
                state.update(observed=stamp, since=now, failures=0)
            if force or now - state['since'] >= 1.5:
                ready.append(path)
        return ready

    def process(self, paths, progress=lambda s: None, cancelled=lambda: False):
        messages = []
        for path in paths:
            if cancelled():
                break
            state = self.files[path]
            try:
                before = self.stamp(path)
                digest = hashlib.sha256(Path(path).read_bytes()).digest()
                if digest != state['digest']:
                    rows = read_rows(path)
                    if self.stamp(path) != before:
                        continue
                    messages.append(import_edits(self.service, path, progress, cancelled, rows))
                if self.stamp(path) != before:
                    continue
                state.update(accepted=before, digest=digest, failures=0)
            except Exception as exc:
                state['failures'] += 1
                state['since'] = time.monotonic()
                if state['failures'] == 1:
                    self.service.store.log('WARNING', f'Не удалось прочитать сохранённые правки; повторим: {exc}')
                if state['failures'] >= 10:
                    state['accepted'] = state['observed']
                    self.service.store.log('ERROR', f'Закройте редактор, исправьте файл и сохраните повторно: {path}: {exc}')
        return '\n'.join(messages) or 'Ожидание сохранения правок в редакторе.'

    def close(self):
        self.temp.cleanup()
        self.files.clear()
