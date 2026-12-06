"""Run a named Lean check and return the locator of its original receipt."""
from __future__ import annotations

import hashlib
import json
import os
from contextlib import contextmanager
from pathlib import Path
import time
from uuid import uuid4

from pharos.core._util import data_path
from pharos.integrations import lean, lean_diagnostics, lean_evidence
from pharos.request import CURRENT


class LeanCheckTimeout(TimeoutError):
    def __init__(self, stage: str, message: str):
        super().__init__(message)
        self.stage = stage


def check_deadline(deadline, stage, operation='Lean check'):
    if time.monotonic() >= deadline:
        raise LeanCheckTimeout(stage, f'{operation} timed out during {stage.replace("_", " ")}')


@contextmanager
def published_evidence(result):
    """Carry an already confirmed original through a later API timeout."""
    try:
        yield
    except TimeoutError as exc:
        if result.get('receipt_file') and result.get('receipt_sha256'):
            exc.committed_receipt = {name: result[name] for name in ('receipt_file', 'receipt_sha256')}
        raise


def timeout_response(root, exc, *, default_stage, source, theorem, mode, paper_only, scope=None):
    stage = getattr(exc, 'stage', default_stage)
    detail = {'code': 'timeout', 'stage': stage, 'message': str(exc)}
    result = {'status': 'timeout', 'linked': False, 'error': detail}
    if getattr(exc, 'committed_receipt', None):
        result['committed_receipt'] = exc.committed_receipt
    else:
        result.update(_diagnose(root, {'error': str(exc), 'error_detail': detail}, 'timeout',
                               source, theorem, mode, paper_only, scope, time.monotonic()))
    return result


def _diagnose(root, receipt, status, source, theorem, mode, paper_only, scope, deadline):
    context = CURRENT.get() or {}
    return lean_diagnostics.record(root, receipt, status, source=source, theorem=theorem,
                                   mode=mode, paper_only=paper_only, caller=context.get('caller', ''),
                                   scope=scope, deadline=deadline)


def resolve_deadline(timeout, deadline=None):
    maximum = float(os.environ.get('PHAROS_LEAN_MAX_TIMEOUT', '180'))
    if not 0 < timeout <= maximum:
        raise ValueError(f'timeout must be positive and at most {maximum:g} seconds')
    limit = time.monotonic() + timeout
    return limit if deadline is None else min(limit, deadline)


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _public_receipt(receipt):
    """Keep the tool envelope small; full build evidence stays in result."""
    public = {key: value for key, value in receipt.items() if key not in {
        'dependencies', 'dependency_manifest', 'owned_build',
        'source_snapshot', 'owned_source_snapshots'}}
    build = receipt.get('owned_build')
    if isinstance(build, dict):
        modules = [{key: item.get(key) for key in ('module', 'returncode', 'rebuilt')}
                   for item in build.get('modules', [])]
        public['owned_build'] = {
            'summary': True, 'configuration_sha256': build.get('configuration_sha256'),
            'modules': modules,
            'rebuilt_count': sum(item['rebuilt'] is True for item in modules),
            'reused_count': sum(item['rebuilt'] is False and item['returncode'] == 0 for item in modules)}
    return public


def check_declaration(root: Path, *, source: str, theorem: str, project=None,
                      mode: str = 'proof', timeout: float = 180,
                      deadline: float | None = None, paper_only: bool = False,
                      runtime_root: str | Path | None = None, failure_scope: dict | None = None) -> dict:
    """Execute using the existing Lake project and validate the unchanged full receipt."""
    deadline = resolve_deadline(timeout, deadline)
    if mode not in {'declaration', 'statement', 'proof'}:
        raise ValueError('Invalid Lean check mode')
    if not isinstance(theorem, str) or not theorem.strip():
        raise ValueError('Provide the exact Lean declaration name')
    root = Path(root).resolve()
    path = data_path(root, source)
    if not path.is_file() or path.suffix != '.lean':
        raise ValueError('Provide an existing Lean source inside the data root')
    project = project or os.environ.get('PHAROS_LEAN_PROJECT')
    if not project:
        raise ValueError('PHAROS_LEAN_PROJECT must name the existing Lake project')
    # The public catalog can recover from raw research receipts. Paper receipts
    # therefore need their own directory, including their publication witnesses.
    folder = 'paper-receipts' if paper_only else 'receipts'
    receipt_path = data_path(root, Path('formal') / folder / (uuid4().hex + '.json'))
    receipt = lean.check_file(path, project, theorem=theorem, timeout=timeout,
                              deadline=deadline, result_file=receipt_path,
                              capture_declaration=True, capture_dependencies=True,
                              mode=mode, read_only_project=paper_only, runtime_root=runtime_root,
                              compact_failures=True)
    result = {'status': receipt['status'], 'linked': False}
    if receipt.get('status') not in {'checked', 'formalized', 'verified'}:
        detail = receipt.get('error_detail') or {}
        if detail.get('code') == 'timeout' or 'timed out' in str(receipt.get('error', '')).lower():
            result['status'] = 'timeout'
        diagnostic = _diagnose(root, receipt, result['status'], path.relative_to(root).as_posix(),
                               theorem, mode, paper_only, failure_scope, deadline)
        result.update(diagnostic)
        result['receipt'] = (lean_diagnostics.compact_receipt(receipt) if 'diagnostic' in diagnostic
                             else _public_receipt(receipt))
        if result['status'] == 'timeout':
            interrupted = (receipt.get('timings') or {}).get('interrupted_stage') or {}
            result['error'] = {'code': 'timeout', 'stage': detail.get('stage') or interrupted.get('stage', 'lean_execution'),
                               'message': result['receipt'].get('error')}
        return result
    if not receipt_path.is_file():
        raise ValueError('Lean did not save its original receipt')
    receipt_bytes = receipt_path.read_bytes()
    saved = json.loads(receipt_bytes)
    # Normalize Python-only containers (for example tuple) to their JSON form.
    normalized = json.loads(json.dumps(receipt, ensure_ascii=False))
    differences = sorted(key for key in set(saved) | set(normalized)
                         if saved.get(key) != normalized.get(key))
    if differences:
        raise ValueError('Lean return differs from its saved receipt: ' + ', '.join(differences))
    receipt = saved
    result['receipt'] = _public_receipt(receipt)
    if receipt.get('theorem') != theorem or receipt.get('mode') != mode:
        raise ValueError('Lean receipt does not match the requested declaration and mode')
    if Path(receipt.get('source') or '.').resolve() != path or Path(receipt.get('result') or '.').resolve() != receipt_path:
        raise ValueError('Lean receipt does not match the requested source and result paths')
    if mode == 'declaration' and (receipt['status'] != 'checked' or receipt.get('proof_status') != 'not_checked'):
        raise ValueError('Declaration-only checking cannot establish a proof')
    if mode == 'proof' and (receipt['status'] != 'verified' or receipt.get('proof_status') != 'verified'):
        raise ValueError('Lean did not verify the selected proof')
    if mode == 'statement' and receipt['status'] not in {'formalized', 'verified'}:
        raise ValueError('Lean did not verify the selected proposition statement')
    if receipt.get('root_declaration', {}).get('name') != theorem:
        raise ValueError('Lean root declaration differs from the requested name')
    if _digest(path) != receipt.get('source_sha256'):
        raise ValueError('Lean source changed during checking')
    # check_file has already validated the full dependency inventory.
    receipt_sha = hashlib.sha256(receipt_bytes).hexdigest()
    lean_evidence.require_publication(receipt, receipt_path=receipt_path, receipt_sha256=receipt_sha)
    locator = {'source': str(path.relative_to(root)), 'source_sha256': receipt['source_sha256'],
               'receipt_file': str(receipt_path.relative_to(root)), 'receipt_sha256': receipt_sha,
               'graph_id': lean_evidence.graph_id(receipt_sha)}
    with published_evidence(locator):
        check_deadline(deadline, 'receipt_validation')
        dependencies = receipt.get('dependencies') or {}
        if dependencies.get('root') != theorem or dependencies.get('complete') is not True:
            raise ValueError('Lean dependency export is incomplete or has a different root')
        found = [node for node in dependencies.get('nodes', []) if node.get('name') == theorem]
        if len(found) != 1:
            raise ValueError('Lean receipt does not resolve exactly one requested declaration')
        if receipt.get('root_declaration') != found[0]:
            raise ValueError('Lean root and dependency export disagree')
        module, revision = lean_evidence.declaration_identity(locator, receipt, found[0])
        result.update(locator, declaration={'module': module, 'name': theorem, 'revision': revision,
                                            'kind': found[0].get('kind'), 'proof_status': receipt.get('proof_status')})
        check_deadline(deadline, 'declaration_binding')
    return result


def confirm_check_inputs(root: Path, result: dict, deadline: float):
    """Recheck bytes after a caller's work, before using the receipt binding."""
    path = data_path(root, result['source'])
    receipt_path = data_path(root, result['receipt_file'])
    if _digest(path) != result['source_sha256'] or _digest(receipt_path) != result['receipt_sha256']:
        raise ValueError('Lean source or execution receipt changed during final validation')
    check_deadline(deadline, 'final_source_validation')
