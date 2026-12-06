"""Bind an execution to a registered Blueprint node and phase."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from pharos.request import CURRENT


def check_blueprint_node(root: Path, *, document, node_id: str | None, source: str, theorem: str,
                         stage: str = 'statement', proof_id: str | None = None,
                         mode: str = 'proof', timeout: float = 180,
                         deadline: float | None = None, publish_declaration: bool = False,
                         publisher=None, fact_id: str | None = None) -> dict[str, Any]:
    """Check one candidate against a frozen Blueprint node, without asserting correspondence."""
    from pharos.blueprint import parse_document
    from pharos.integrations import lean_check

    root = Path(root).resolve()
    deadline = lean_check.resolve_deadline(timeout, deadline)
    if mode not in {'declaration', 'statement', 'proof'} or stage not in {'statement', 'proof'}:
        raise ValueError('Invalid check mode or Blueprint phase')
    if publish_declaration:
        from pharos.blueprint.registry import is_paper_document
        if is_paper_document(root, document):
            raise ValueError('A registered paper must keep its Lean check separate from the research catalog')
    document_view = parse_document(root, document, deadline=deadline)
    if document_view['problems']:
        raise ValueError('Blueprint document has unresolved structural problems')
    if node_id is None:
        if len(document_view['nodes']) != 1:
            raise ValueError('Select node_id when the document does not have exactly one node')
        node_id = document_view['nodes'][0]['node_id']
    node = next((n for n in document_view['nodes'] if n['node_id'] == node_id), None)
    if node is None:
        raise ValueError('Unknown or stale Blueprint node')
    if stage == 'proof':
        proof = next((p for p in node['proofs'] if p['proof_id'] == proof_id), None)
        if proof is None:
            raise ValueError('Select the exact proof of the Blueprint node')
        candidates = proof['lean_candidates']
    else:
        if proof_id is not None:
            raise ValueError('A statement check cannot select a proof')
        candidates = node['lean_candidates']
    if theorem not in [item['name'] for item in candidates]:
        raise ValueError('Lean declaration is not registered in this node and phase')

    context = CURRENT.get() or {}
    result = lean_check.check_declaration(root, source=source, theorem=theorem,
        project=context.get('config', {}).get('lean_project'), deadline=deadline,
        timeout=timeout, mode=mode, paper_only=not publish_declaration,
        runtime_root=context.get('config', {}).get('runtime_root'),
        failure_scope={'document': str(document), 'document_revision': document_view['document_revision'],
                       'node_id': node_id, 'stage': stage, 'proof_id': proof_id, 'fact_id': fact_id})
    result.update(node_id=node_id, stage=stage, proof_id=proof_id)
    if 'declaration' not in result:
        return result
    with lean_check.published_evidence(result):
        current = parse_document(root, document, deadline=deadline)
        if current['document_revision'] != document_view['document_revision'] or current['problems']:
            raise ValueError('Blueprint document changed during checking')
        published = publish_declaration and publisher is not None and publisher(root, result, deadline)
        if published is False:
            lean_check.confirm_check_inputs(root, result, deadline)
        result['document_revision'] = current['document_revision']
        lean_check.check_deadline(deadline, 'declaration_binding', 'Blueprint check')
    return result
