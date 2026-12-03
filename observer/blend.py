"""The only module which reads/writes .blend content. Uses supplied Blendlib 1.4.4."""
from pathlib import Path
from blendlib import BlendFile
from .paths import fingerprint, relative, resolve, path_key


def read_libraries(path):
    # Avoid mmap: the supplied library can retain exported buffers on close.
    with BlendFile.open(path, strict_279=True, lazy=True) as bf:
        return [(lib.filepath, resolve(lib.filepath, path)) for lib in bf.libraries]


def repair(path, replacements):
    """Write directly to the original file via Blendlib, once per owner.

    No temporary file, backup, fsync or atomic replacement. A write failure can
    damage the original. External writers must be stopped before calling this.
    """
    source = Path(path)
    if source.is_symlink():
        raise ValueError('Запись через символическую ссылку не поддерживается')
    before = fingerprint(source)
    expected = {}
    for raw, target in replacements.items():
        if not Path(target).is_file():
            raise FileNotFoundError(f'Библиотека не найдена: {target}')
        expected[raw] = relative(target, path)
    with BlendFile.open(source, strict_279=True) as bf:
        libs = bf.libraries
        found = {lib.filepath for lib in libs}
        absent = set(expected) - found
        if absent:
            raise ValueError(f'Ссылки изменились с момента индексации: {sorted(absent)}')
        for lib in libs:
            raw = lib.filepath
            if raw in expected:
                lib.filepath = expected[raw]
                lib.abs_filepath = replacements[raw]
        if fingerprint(source) != before:
            raise RuntimeError('Файл изменился во время обработки; повторите индексацию')
        bf.save(source)
    # Read-back verification does not write or reopen a file for synchronization.
    actual = {(raw, path_key(target)) for raw, target in read_libraries(source)}
    for raw, target in replacements.items():
        if (expected[raw], path_key(target)) not in actual:
            raise ValueError('Проверка записанного пути не пройдена; файл уже был записан')
