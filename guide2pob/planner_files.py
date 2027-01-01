"""Hash-based ownership and modification protection for generated guide files."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile

from .buildfile import safe_filename
from .planner_validation import validate_build_document

MANIFEST = '.guide2pob-exports.json'


class ExportError(ValueError):
    """An export cannot proceed safely."""


def _component(value):
    name = safe_filename(value).strip(' .') or 'Build'
    if re.match(r'^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)', name, re.I):
        name = '_' + name
    return name


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _atomic_write(path, data):
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            temp = Path(handle.name)
            handle.write(data)
        os.replace(temp, path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def _hash_file(path):
    if path.is_symlink() or not path.is_file():
        return None
    return _digest(path.read_bytes())


def _record_type(record):
    # v1 recorded only .build exports and did not have a type field.
    return record.get('type', 'build')


def _belongs(record, owner, kind, file_type):
    return (record is not None and record.get('source') == owner
            and record.get('kind') == kind and _record_type(record) == file_type)


def _valid_records(records):
    return isinstance(records, dict) and all(
        isinstance(record, dict)
        and isinstance(record.get('source'), str)
        and isinstance(record.get('kind'), str)
        and isinstance(record.get('sha256'), str)
        and re.fullmatch(r'[0-9a-f]{64}', record['sha256'])
        and isinstance(_record_type(record), str)
        for record in records.values())


def _read_manifest(path):
    if path.is_symlink():
        raise ExportError('Refusing to use a symlinked guide export manifest')
    if not path.exists():
        return {}, {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (ValueError, OSError) as exc:
        raise ExportError(f'Cannot read guide export manifest {path}: {exc}') from exc
    if not isinstance(data, dict) or data.get('version') not in (1, 2):
        raise ExportError('Unsupported guide export manifest')
    records = data.get('files')
    native = data.get('native_files', {})
    if not _valid_records(records) or not _valid_records(native):
        raise ExportError('Invalid guide export manifest')
    if any(name in ('', '.', '..', MANIFEST) or '/' in name or '\\' in name
           or ':' in name for name in records):
        raise ExportError('Invalid portable filename in guide export manifest')
    return records, native


def guide_export_dir(root, slug):
    """Return/create a single portable output directory for the guide."""
    directory = Path(root).expanduser() / _component(slug)
    if directory.is_symlink():
        raise ExportError('Refusing to use a symlinked guide export folder')
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _type_matches_path(path, file_type):
    name = path.name.casefold()
    endings = {'build': '.build', 'pob-code': '.pob.txt',
               'pob-xml': '.pob.xml'}
    return file_type in endings and name.endswith(endings[file_type])


class ExportManifest:
    """Manage one export folder, with a source and import-kind ownership scope.

    Portable records use direct filenames; native records use absolute path
    keys, but only the current explicitly selected native destination is ever
    written. Native records are never used as deletion targets.
    """

    def __init__(self, directory, *, source, slug, kind='merged'):
        self.directory = Path(directory).expanduser()
        if self.directory.is_symlink():
            raise ExportError('Refusing to use a symlinked guide export folder')
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / MANIFEST
        self.files, self.native = _read_manifest(self.path)
        self.owner = _digest(str(source or slug).encode('utf-8'))
        self.kind = kind
        self.written = set()

    def save(self):
        payload = json.dumps({'version': 2, 'files': self.files,
                              'native_files': self.native},
                             indent=2, sort_keys=True).encode('utf-8')
        if _hash_file(self.path) != _digest(payload):
            _atomic_write(self.path, payload)

    def _record(self, payload, file_type):
        return {'source': self.owner, 'kind': self.kind, 'type': file_type,
                'sha256': _digest(payload)}

    def _existing(self):
        entries = {}
        for path in sorted(self.directory.iterdir()):
            entries.setdefault(path.name.casefold(), []).append(path)
        return entries

    def _available(self, paths, file_type, payload):
        if not paths:
            return True
        if len(paths) != 1:
            return False
        path = paths[0]
        record = self.files.get(path.name)
        current = _hash_file(path)
        return (_belongs(record, self.owner, self.kind, file_type)
                and current is not None
                and current in (record['sha256'], _digest(payload)))

    def write_group(self, stem, entries):
        """Write related (extension, bytes, type) entries with a shared stem.

        Never split the PoB code/XML pair on a conflict. Untracked files,
        foreign ownership and locally changed files reserve their names.
        An owned file whose bytes already match the new export is not rewritten.
        """
        entries = list(entries)
        if not entries:
            return []
        existing = self._existing()
        attempt = 1
        while True:
            suffix = '' if attempt == 1 else f' ({attempt})'
            candidate = stem[:120 - len(suffix)].rstrip(' .') + suffix
            filenames = [candidate + extension for extension, _, _ in entries]
            keys = [filename.casefold() for filename in filenames]
            if all(key not in self.written and self._available(
                    existing.get(key, []), file_type, payload)
                    for key, (_, payload, file_type) in zip(keys, entries)):
                break
            attempt += 1

        paths = []
        for filename, key, (_, payload, file_type) in zip(filenames, keys, entries):
            path = existing.get(key, [self.directory / filename])[0]
            if (path.exists() or path.is_symlink()) and not self._available(
                    [path], file_type, payload):
                raise ExportError(f'Export destination changed during write: {path}')
            if _hash_file(path) != _digest(payload):
                _atomic_write(path, payload)
            self.files[path.name] = self._record(payload, file_type)
            self.written.add(key)
            paths.append(path)
        if attempt != 1:
            print(f'note: preserved existing export name(s); using {candidate}',
                  file=sys.stderr)
        return paths

    def cleanup(self, file_types):
        """Remove only stale, unchanged files in an explicitly refreshed scope."""
        if self.kind != 'merged':
            return
        existing = self._existing()
        for filename, record in list(self.files.items()):
            file_type = _record_type(record)
            key = filename.casefold()
            if (key in self.written or file_type not in file_types
                    or not _belongs(record, self.owner, self.kind, file_type)):
                continue
            paths = existing.get(key, [])
            if len(paths) == 1 and paths[0].name == filename:
                path = paths[0]
                if (_type_matches_path(path, file_type)
                        and _hash_file(path) == record['sha256']):
                    path.unlink()
            del self.files[filename]

    def write_native(self, path, payload, *, force=False):
        """Write a native PoB copy only if unchanged, identical or forced.

        A modified/untracked destination is not renamed or deleted. Its fresh
        version remains in the portable export. An identical existing native
        file can be adopted without writing it.
        """
        path = Path(path)
        key = os.path.normcase(os.path.abspath(path))
        if path.is_symlink() or path.parent.is_symlink():
            raise ExportError(f'Refusing to write symlinked native PoB path: {path}')
        current = _hash_file(path)
        new_hash = _digest(payload)
        record = self.native.get(key)
        owned = _belongs(record, self.owner, self.kind, 'native-pob')
        exists = path.exists()
        if exists and current is None:
            raise ExportError(f'Native PoB destination is not a regular file: {path}')
        if exists and not force and (record is not None and not owned
                or current != new_hash and not (owned and current == record['sha256'])):
            print(f'warning: preserved modified or untracked native PoB build: {path}; '
                  'use --force to replace it with the new export', file=sys.stderr)
            return False
        if current != new_hash:
            _atomic_write(path, payload)
        self.native[key] = self._record(payload, 'native-pob')
        self.save()
        return True


def write_guide_buildfiles(root, slug, documents, *, source, kind='merged',
                           directory=None):
    """Write named Build Planner documents and clean obsolete managed routes."""
    documents = list(documents)
    if not documents:
        raise ExportError('No Build Planner documents to export')
    # Validate the entire batch before writing or cleaning any managed files.
    for _, doc in documents:
        validate_build_document(doc)
    if directory is None:
        directory = guide_export_dir(root, slug)
    manifest = ExportManifest(directory, source=source, slug=slug, kind=kind)
    paths = []
    for label, doc in documents:
        payload = json.dumps(doc, indent=2).encode('utf-8')
        paths.extend(manifest.write_group(_component(label or 'Build'),
                                          [('.build', payload, 'build')]))
    manifest.cleanup({'build'})
    manifest.save()
    return [str(path) for path in paths]
