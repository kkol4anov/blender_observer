"""Blender // paths are relative to the owning blend, not the working directory."""
import os


def canonical(path):
    return os.path.abspath(os.path.normpath(os.fspath(path)))


def path_key(path):
    """Case-insensitive identity on Windows only; never used for display or saving."""
    return os.path.normcase(canonical(path))


def resolve(raw, owner):
    if not raw or '\ufffd' in raw:
        raise ValueError('Пустой или некорректно декодированный путь библиотеки')
    if raw.startswith('//'):
        return canonical(os.path.join(os.path.dirname(owner), raw[2:].replace('\\', os.sep)))
    if not os.path.isabs(raw):
        raise ValueError(f'Неоднозначный путь библиотеки: {raw!r}')
    return canonical(raw)


def relative(target, owner):
    try:
        return '//' + os.path.relpath(target, os.path.dirname(owner)).replace('\\', '/')
    except ValueError:  # Different Windows drives.
        return canonical(target)


def within(path, directory):
    try:
        return os.path.commonpath([path_key(path), path_key(directory)]) == path_key(directory)
    except ValueError:
        return False


def fingerprint(path):
    s = os.stat(path)
    return s.st_mtime_ns, s.st_size


class DiskSpelling:
    """Recover stored component spelling on Windows, including a missing leaf's parents.

    Cache directory listings only for one operation; a later scan sees case-only renames.
    Drive / UNC server names have no recoverable directory-entry spelling.
    """
    def __init__(self, windows=None):
        self.windows = os.name == 'nt' if windows is None else windows
        self.directories = {}
        self.paths = {}

    def __call__(self, path):
        path = canonical(path)
        if not self.windows:
            return path
        if path in self.paths:
            return self.paths[path]
        parent, name = os.path.split(path)
        if not name or parent == path:
            return path
        parent = self(parent)
        if parent not in self.directories:
            try:
                with os.scandir(parent) as entries:
                    names = {}
                    for entry in entries:
                        names.setdefault(entry.name.casefold(), []).append(entry.name)
                self.directories[parent] = names
            except OSError:
                self.directories[parent] = {}
        matches = self.directories[parent].get(name.casefold(), [])
        # In Windows directories with case sensitivity enabled, do not guess collisions.
        actual = name if name in matches or len(matches) != 1 else matches[0]
        result = os.path.join(parent, actual)
        self.paths[path] = result
        return result


def display_link(raw, target, owner):
    """Display corrected spelling; the unmodified raw string remains the write key."""
    if path_key(resolve(raw, owner)) != path_key(target):
        return raw  # A pending owner move can change meaning, not merely letter case.
    return relative(target, owner) if raw.startswith('//') else target
