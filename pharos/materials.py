"""Freeze an input once and recheck that exact input at later task boundaries."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from pharos.core._util import data_path, utf8_text
from pharos.tasks import TaskStore, digest


_FACT_MATERIAL_SUFFIXES = {Path('fact_graph/facts'): '.md', Path('fact_graph/_revoked'): '.md',
                           Path('fact_graph/verification'): '.json'}


def _raw_digest(path):
    value = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(chunk)
    return value.hexdigest()


def _check_inline_digest(item):
    if 'text' in item and 'sha256' in item and digest(item['text']) != item['sha256']:
        raise ValueError('Material fingerprint differs from its inline text')


class TaskMaterials:
    def __init__(self, root):
        self.root = root

    def _fact_files(self, item, *, origin_root=None):
        # A path-only input may select a fact or an association from the store.
        # Ordinary paths and inline text are usable without the fact provider.
        path = item.get('path')
        if path:
            relative = Path(path.replace('\\', '/'))
            if relative.is_absolute():
                base = Path(origin_root) if origin_root else self.root
                relative = relative.relative_to(base) if relative.is_relative_to(base) else Path()
            suffix = _FACT_MATERIAL_SUFFIXES.get(relative.parent)
        else:
            suffix = None
        if item.get('fact_id') is None and (suffix is None or relative.suffix.lower() != suffix):
            return None
        from pharos.core.fact_files import FactFiles
        return FactFiles(self.root)

    def freeze(self, materials):
        result = []
        for material in materials:
            if not isinstance(material, dict):
                raise ValueError('Each material must be an object with a fact_id, path or text')
            item = dict(material)
            if 'path' in item and (not isinstance(item['path'], str) or not item['path'].strip()):
                raise ValueError('Material path must be a nonempty string')
            path = data_path(self.root, item['path']) if 'path' in item else None
            if path is not None:
                item['path'] = str(path.relative_to(self.root))
            if item.get('binding_kind') == 'raw_sha256':
                if path is None or 'text' in item:
                    raise ValueError('Raw bound material needs a path and cannot inline text')
                raw_sha = _raw_digest(path)
                if item.get('raw_sha256') not in (None, raw_sha):
                    raise ValueError('Bound material byte fingerprint differs')
                item.update(raw_sha256=raw_sha, sha256=raw_sha, size=path.stat().st_size)
                result.append(item)
                continue
            files = self._fact_files(item)
            fact_id = files.material_fact(item) if files else None
            if fact_id is not None:
                from pharos.core.fact_files import material_revision
                original = files.resolve_fact(fact_id, material_revision(item), path=path)
                path, text = original.path, original.text
                item.update(fact_id=fact_id, revision=original.revision)
            elif path is not None:
                text = path.read_text(encoding='utf-8')
            elif isinstance(item.get('text'), str):
                _check_inline_digest(item)
                result.append(item)
                continue
            else:
                raise ValueError('Material needs a fact_id, path or text')
            fingerprint = digest(text)
            if 'text' in item and item['text'] != text:
                raise ValueError('Material text differs from its path')
            if 'sha256' in item and item['sha256'] != fingerprint:
                raise ValueError('Material fingerprint differs from the selected original')
            item.update(path=str(path.relative_to(self.root)), sha256=fingerprint, text=text)
            result.append(item)
        return result

    def _historical(self, row, item):
        if not row or row.get('original_path') != item['path'] or row.get('sha256') != item.get('sha256'):
            raise ValueError('无法确认：Historical material location differs from its frozen input')
        if row.get('status') != 'available' or not row.get('path'):
            raise ValueError('无法确认：Exact historical material is unavailable: ' + item['path'])
        path = data_path(self.root, row['path'])
        try:
            data = path.read_bytes()
        except FileNotFoundError as exc:
            raise ValueError('无法确认：Exact historical material is unavailable: ' + item['path']) from exc
        if row.get('raw_sha256') and hashlib.sha256(data).hexdigest() != row['raw_sha256']:
            raise ValueError('无法确认：Historical material bytes changed: ' + item['path'])
        return path, utf8_text(data)

    def _current(self, files, identity, path, text, *, migrated):
        kind, fact_id = identity
        active = files.fact_path(fact_id)
        if not active.is_file():
            raise ValueError('Reviewed fact was revoked or is missing: ' + fact_id)
        current_path = files.association_path(fact_id) if kind == 'association' else active
        if current_path == path:
            return text
        current = current_path.read_text(encoding='utf-8')
        bound = current
        if current != text and migrated and kind == 'association':
            # A migration wrapper can identify the exact original association.
            outer = json.loads(current)
            archive = outer.get('archive', {})
            if outer.get('schema_version') == 3 and archive.get('association_file') and not outer.get('correspondence'):
                data = data_path(self.root, archive['association_file']).read_bytes()
                if hashlib.sha256(data).hexdigest() != archive.get('association_sha256'):
                    raise ValueError('Archived association changed')
                bound = utf8_text(data)
        if bound != text or kind == 'revoked':
            raise ValueError('Previously reviewed fact or association changed; submit a new review')
        return current

    def verified(self, task, *, applied=False, require_current=False, current_records=None):
        """Return freshly read originals. A relocation is usable only with its frozen bindings."""
        if digest(task['input']) != task['input_sha256']:
            raise ValueError('Task input was changed after creation')
        items = task['application'].get('materials_after') if applied else task['input'].get('materials', [])
        if not isinstance(items, list):
            raise ValueError('无法确认：Frozen task material list is missing or invalid')
        located_after = applied and task['application'].get('material_paths') == 'data_root'
        locations = None if located_after else TaskStore(self.root).material_locations(task)
        rows = {row['index']: row for row in locations['applied_materials' if applied else 'input_materials']} if locations else {}
        result = []
        for index, original in enumerate(items):
            item = dict(original)
            if not item.get('path'):
                if item.get('fact_id') and require_current:
                    raise ValueError('无法确认：Reviewed fact has no frozen original: ' + item['fact_id'])
                _check_inline_digest(item)
                result.append(item)
                continue
            if item.get('binding_kind') == 'raw_sha256':
                path = data_path(self.root, item['path'])
                if locations is not None:
                    row = rows.get(index)
                    if not row or row.get('original_path') != item['path'] or row.get('status') != 'available' or not row.get('path'):
                        raise ValueError('Exact historical bound material is unavailable')
                    path = data_path(self.root, row['path'])
                if _raw_digest(path) != item.get('raw_sha256'):
                    raise ValueError('Bound material bytes changed: ' + item['path'])
                item['path'] = str(path.relative_to(self.root))
                result.append(item)
                continue
            origin_root = (locations or {}).get('origin_root')
            files = self._fact_files(item, origin_root=origin_root)
            identity = files.identify(item['path'], origin_root=origin_root) if files else None
            if locations is not None:
                path, text = self._historical(rows.get(index), item)
            else:
                path = data_path(self.root, item['path'])
                try:
                    text = path.read_text(encoding='utf-8')
                except FileNotFoundError as exc:
                    raise ValueError('无法确认：Task material has changed or is unavailable: ' + item['path']) from exc
            if digest(text) != item.get('sha256') or ('text' in item and text != item['text']):
                raise ValueError('Task material has changed: ' + item['path'])
            if item.get('fact_id') and identity is None:
                files.material_fact(item)
                identity = ('fact', item['fact_id'])
            if identity and identity[0] in {'fact', 'revoked'}:
                from pharos.core.fact_files import fact_content_digest, material_revision, recorded_fact_id
                if (item.get('fact_id', identity[1]) != identity[1] or recorded_fact_id(text) != identity[1]):
                    raise ValueError('Frozen material fact_id and original conflict')
                revision = fact_content_digest(text)
                if material_revision(item) not in (None, revision):
                    raise ValueError('Frozen material differs from its selected mathematical revision')
                item.update(fact_id=identity[1], revision=revision)
            elif item.get('fact_id'):
                raise ValueError('Frozen material fact_id and path conflict')
            if require_current and identity:
                current = self._current(files, identity, path, text, migrated=locations is not None)
                if current_records is not None:
                    current_records[identity] = (index, current)
            item.update(path=str(path.relative_to(self.root)), text=text)
            result.append(item)
        return result
