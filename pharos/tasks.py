"""Portable task records with atomic publication and explicit host handoff."""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from pathlib import Path

from pharos.core._util import append_jsonl, atomic_text, utc_now
from pharos.platform import file_lock

TERMINAL = {'completed', 'failed', 'cancelled'}


def paper_requirements(value=None):
    """Freeze the requested scope without importing the optional paper builder."""
    if value is None:
        return {'level': 'ordinary'}
    if (not isinstance(value, dict) or set(value) != {'level'}
            or value['level'] not in ('ordinary', 'statements', 'proof_route')):
        raise ValueError('paper_requirements must contain only level: ordinary, statements or proof_route')
    return dict(value)


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode('utf-8')).hexdigest()


class TaskStore:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.directory = self.root / 'tasks'

    def path(self, task_id):
        if not isinstance(task_id, str) or not re.fullmatch(r'[a-f0-9]{24}', task_id):
            raise ValueError('Invalid task_id')
        path = self.directory / task_id
        if path.resolve().parent != self.directory.resolve():
            raise ValueError('Task path escapes its store')
        return path

    def get(self, task_id):
        return json.loads((self.path(task_id) / 'task.json').read_text(encoding='utf-8'))

    def list(self):
        if not self.directory.exists():
            return []
        return [self.get(p.parent.name) for p in sorted(self.directory.glob('*/task.json'))]

    def material_locations(self, task):
        path = self.path(task['task_id']) / 'material-locations.json'
        if not path.is_file():
            return None
        locations = json.loads(path.read_bytes())
        if (not isinstance(locations, dict) or locations.get('schema_version') != 1
                or locations.get('input_sha256') != task['input_sha256']):
            raise ValueError('无法确认：Historical material locations do not bind this task input')
        return locations

    def save(self, record):
        record['updated_at'] = utc_now()
        atomic_text(self.path(record['task_id']) / 'task.json',
                    json.dumps(record, ensure_ascii=False, indent=2) + '\n')

    def event(self, task_id, kind, payload):
        append_jsonl(self.path(task_id) / 'events.jsonl',
                     {'at': utc_now(), 'kind': kind, 'payload': payload})

    def create(self, payload, *, creator, request_id=None):
        fingerprint = digest(payload)
        self.directory.mkdir(parents=True, exist_ok=True)
        with file_lock(self.directory / '.create.lock'):
            if request_id:
                for old in self.list():
                    if old.get('request_id') == request_id:
                        if old['input_sha256'] != fingerprint:
                            raise ValueError('request_id already refers to different task input')
                        return old
            task_id = uuid.uuid4().hex[:24]
            record = {'schema_version': 1, 'task_id': task_id, 'input': payload,
                      'input_sha256': fingerprint, 'request_id': request_id,
                      'creator': creator, 'status': 'pending', 'attempt': 0,
                      'created_at': utc_now(), 'execution': None, 'result': None}
            self.save(record)
            self.event(task_id, 'created', {'input_sha256': fingerprint})
            return record

    def start(self, task_id, execution, *, with_claim=False):
        with file_lock(self.path(task_id) / '.lock'):
            task = self.get(task_id)
            if task['status'] not in {'pending', 'paused'}:
                # A repeated acknowledgement must not run it twice.
                if task['status'] == 'running' and task['execution'] == execution:
                    return (task, False) if with_claim else task
                raise ValueError('Task is not pending; inspect its existing attempt')
            task.update(status='running', execution=execution, attempt=task['attempt'] + 1)
            self.save(task)
            self.event(task_id, 'started', execution)
            return (task, True) if with_claim else task

    def cancel(self, task_id):
        with file_lock(self.path(task_id) / '.lock'):
            task = self.get(task_id)
            if task['status'] in TERMINAL:
                return task
            task['status'] = 'cancelled' if task['status'] == 'pending' else 'cancel_requested'
            self.save(task)
            self.event(task_id, 'cancel_requested', {})
            return task

    def complete(self, task_id, result, provenance, status='completed'):
        if status not in TERMINAL | {'unknown', 'paused'}:
            raise ValueError('Unsupported result status')
        with file_lock(self.path(task_id) / '.lock'):
            task = self.get(task_id)
            result_hash = digest({'result': result, 'provenance': provenance, 'status': status})
            if task['status'] in TERMINAL:
                if task.get('result_sha256') == result_hash:
                    return task
                if task['status'] != 'cancelled':
                    raise ValueError('Completed attempt cannot be overwritten')
            if task['status'] in {'cancel_requested', 'cancelled'} and status != 'cancelled':
                self.event(task_id, 'late_result', {'result': result, 'provenance': provenance})
                return task  # Never promote a late answer.
            if task['status'] not in {'running', 'cancel_requested', 'cancelled'}:
                raise ValueError('Start the task and bind its actual execution before returning results')
            if task.get('execution'):
                for key in ('run_id', 'harness'):
                    if task['execution'].get(key) != provenance.get(key):
                        raise ValueError('Result provenance does not match the started execution')
            task.update(status=status, result=result, provenance=provenance, result_sha256=result_hash)
            self.save(task)
            self.event(task_id, 'result', {'status': status, 'result_sha256': result_hash})
            return task

    def message(self, task_id, text, author):
        if not isinstance(text, str) or not text.strip():
            raise ValueError('Message must not be empty')
        task = self.get(task_id)
        self.event(task_id, 'message', {'author': author, 'text': text})
        return {'task_id': task_id, 'delivery': 'queued', 'status': task['status'],
                'next_action': 'Forward to the bound host session, or include in the next explicit API continuation'}

    def events(self, task_id):
        from pharos.core._util import read_jsonl
        return read_jsonl(self.path(task_id) / 'events.jsonl')
