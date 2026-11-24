"""Confirm a declared input from the task's own frozen list, independently of today's fact."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from pharos.core._util import checked_id, data_path
from pharos.core.fact_files import FactFiles, fact_content_digest, material_revision, recorded_fact_id
from pharos.tasks import TaskStore, digest


@dataclass
class FrozenInput:
    task: dict
    index: int
    references: list
    target: dict
    text_digest: str | None

    @property
    def item(self):
        return self.task['input']['materials'][self.index]


def _task(store, task_id):
    path = data_path(store.root, store.path(task_id) / 'task.json')
    if not path.is_file():
        raise ValueError('Frozen task input is unavailable: ' + task_id)
    task = store.get(task_id)
    if not isinstance(task, dict) or not isinstance(task.get('input'), dict):
        raise ValueError('Invalid frozen task input: ' + task_id)
    if task.get('task_id') != task_id:
        raise ValueError('无法确认：Frozen task input differs from the selected task ID')
    return task


def _check_task(task, task_id, revision):
    if (task.get('task_id') != task_id or task.get('input_sha256') != revision
            or digest(task['input']) != revision):
        raise ValueError('无法确认：Frozen task input differs from the selected revision')


def _fact_id(files, store, task, item):
    path = item.get('path') if isinstance(item, dict) else None
    if isinstance(path, str) and Path(path.replace('\\', '/')).is_absolute():
        locations = store.material_locations(task) or {}
        return files.material_fact(item, origin_root=locations.get('origin_root'))
    return files.material_fact(item)


def _confirmed(task, index, references, fact_id):
    item = task['input']['materials'][index]
    raw = item.get('text')
    text_digest = item.get('sha256')
    if text_digest is not None:
        checked_id(text_digest, 64, 'frozen material digest')
    if raw is not None:
        if not isinstance(raw, str):
            raise ValueError('Invalid frozen material text')
        actual = digest(raw)
        if text_digest is not None and actual != text_digest:
            raise ValueError('Frozen material text differs from its recorded digest')
        text_digest = actual
    target = {'kind': 'fact', 'fact_id': fact_id}
    if fact_id and item.get('path') and text_digest:
        target['material_text_sha256'] = text_digest
        if raw is not None:
            if recorded_fact_id(raw) != fact_id:
                raise ValueError('Frozen material text does not identify the selected fact')
            target['fact_content_sha256'] = fact_content_digest(raw)
    if fact_id and material_revision(item) not in (None, target.get('fact_content_sha256')):
        raise ValueError('Frozen material differs from its selected mathematical revision')
    if 'fact_content_sha256' not in target:
        target['revision_status'] = 'unrecorded'
        target['revision_reason'] = '无法确认当时的数学内容版本，清单没有可核对的原文'
    return FrozenInput(task, index, references, target, text_digest)


def input_at(root, task_id, revision, index):
    checked_id(revision, 64, 'task input revision')
    store = TaskStore(root)
    task = _task(store, task_id)
    _check_task(task, task_id, revision)
    if task['input'].get('kind') == 'review' or index >= len(task['input'].get('materials', [])):
        raise ValueError('No such non-review task input')
    fact_id = _fact_id(FactFiles(root), store, task, task['input']['materials'][index])
    if not fact_id:
        raise ValueError('Selected task material does not reference a fact')
    return _confirmed(task, index, [{'fact_id': fact_id}], fact_id)


def scan_inputs(root, fact_ids, unavailable, *, module=None, name=None, revision=None, graph_id=None):
    """Both overview and relation listing consume these same validated items and reasons."""
    store, files = TaskStore(root), FactFiles(root)
    for path in sorted(store.directory.glob('*/task.json')):
        task_id = path.parent.name
        try:
            task = _task(store, task_id)
            payload = task['input']
            if payload.get('kind') == 'review':
                continue
            checked = False
            for index, item in enumerate(payload.get('materials', [])):
                try:
                    fid = _fact_id(files, store, task, item)
                except ValueError as exc:
                    unavailable.append({'task_id': task_id, 'material_index': index, 'reason': str(exc)})
                    continue
                references = [{'fact_id': fid}] if fid in fact_ids else []
                if (module and name and item.get('module') == module and item.get('name') == name
                        and (revision is None or item.get('revision') == revision)):
                    references.append({k: item[k] for k in ('module', 'name', 'revision') if k in item})
                if graph_id and item.get('graph_id') == graph_id and item.get('name', '') == (name or ''):
                    references.append({k: item[k] for k in ('graph_id', 'name') if k in item})
                if not references:
                    continue
                if not checked:
                    _check_task(task, task_id, task.get('input_sha256'))
                    checked = True
                try:
                    yield _confirmed(task, index, references, fid)
                except ValueError as exc:
                    unavailable.append({'task_id': task_id, 'material_index': index, 'reason': str(exc)})
        except (OSError, ValueError, KeyError, TypeError) as exc:
            unavailable.append({'task_id': task_id, 'reason': str(exc)})
