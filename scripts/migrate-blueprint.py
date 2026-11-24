"""Inventory and convert a frozen Pharos data generation into an isolated root.

Never changes the source. Publishing the result requires a stopped-writer
maintenance window; this converter's lock does not lock the running service.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pharos.blueprint.identity import canonical_bytes, correspondence_group_id
from pharos.core.fact_files import FactFiles, statement_of
from pharos.core.factgraph import fact_content_digest
from pharos.integrations import formal
from pharos.integrations.formal_records import association_record, review_bindings
from pharos.knowledge.blueprint import literal_tex


def digest(data):
    return hashlib.sha256(data).hexdigest()


from pharos.publication_inventory import (
    _check_link_location, _is_link, _link_record, files, generation, install_planned_link,
    scan_tree, validate_lean_attachments,
)


def _draft_target(path):
    from pharos.maintenance import DataAccess
    path = Path(path).absolute()
    for parent in (path, *path.parents):
        if parent == parent.parent:
            break
        gate = DataAccess(parent)
        if gate.paused() or any(gate.control.glob('*.committed.json')):
            raise ValueError('A managed data generation requires scripts/publish-data.py; use a distinct draft target')


def _json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def plan(root, *, paper_sources=None):
    root = Path(root).resolve()
    manifest, fingerprint = generation(root)
    associations, unresolved, references = [], [], []
    for path in sorted((root / 'fact_graph/verification').glob('*.json')):
        outer = _json(path)
        try:
            record, locations = association_record(root, outer)
            gid = record.get('dependency_graph', {}).get('graph_id')
            if not gid:
                raise ValueError('No original declaration export for this association')
            locator, original, receipt, graph = formal.read_snapshot(root, gid)
            node = next(n for n in graph['nodes'] if n['name'] == record['theorem'])
            module, revision = formal._declaration_identity(root, locator, receipt, node)
            member = {'module': module, 'name': record['theorem'], 'revision': revision,
                      'graph_id': gid, 'receipt_file': locator['receipt_file'],
                      'receipt_sha256': locator['receipt_sha256'], 'source': locator['source'],
                      'source_sha256': locator['source_sha256']}
            group_id = correspondence_group_id(record['fact_id'], record['fact_content_sha256'], [member])
            associations.append({'path': path.relative_to(root).as_posix(), 'sha256': digest(path.read_bytes()),
                'fact_id': record['fact_id'], 'fact_content_sha256': record['fact_content_sha256'],
                'group_id': group_id, 'members': [member], 'record': record, 'locations': locations})
        except (OSError, ValueError, KeyError, TypeError, StopIteration) as exc:
            unresolved.append({'path': path.relative_to(root).as_posix(), 'fact_id': path.stem,
                               'code': 'unresolved_original_association', 'reason': str(exc)})
    paper_tasks, lean_tasks = [], []
    for path in sorted((root / 'tasks').glob('*/task.json')):
        task = _json(path)
        if task.get('input', {}).get('kind') == 'paper':
            paper_tasks.append({'path': path.relative_to(root).as_posix(), 'task_id': task.get('task_id'), 'status': task.get('status')})
        request = (task.get('input') or {}).get('continuation') or {}
        if request.get('tool', '').startswith('lean_'):
            lean_tasks.append({'path': path.relative_to(root).as_posix(), 'task_id': task.get('task_id'),
                               'status': task.get('status'), 'request': request})
    # Small textual reference scan. Receipt graphs are evidence, not caller
    # metadata: do not decode or duplicate those multi-megabyte exports here.
    for name, entry in manifest.items():
        if entry.get('type') in ('external_link','internal_link') or entry['size'] > 2_000_000 or not name.endswith(('.json', '.py', '.md', '.tex')) or name.startswith('formal/receipts/'):
            continue
        text = (root / name).read_text(encoding='utf-8-sig', errors='replace')
        if any(token in text for token in ('lean_correspondence', 'schema_version="2"', 'fact_graph/verification/', 'fact_graph\\\\verification\\\\')):
            references.append({'path': name, 'sha256': entry['sha256']})
    paper_plan = None
    if paper_sources:
        from pharos.orchestration.paper_migration import migrate_paper_sources
        paper_plan = migrate_paper_sources(root, root.parent / '.unused-dry-run-target', sources=paper_sources, dry_run=True)
    return {'migration_format_version': 1, 'source': str(root), 'input_generation': fingerprint,
            'files': manifest, 'inventory_groups': {
                'managed_project_inputs':[n for n,v in manifest.items() if not v.get('type') and not n.startswith('lean/.lake/build/')],
                'owned_build_artifacts':[n for n,v in manifest.items() if not v.get('type') and n.startswith('lean/.lake/build/')],
                'links':{n:v for n,v in manifest.items() if v.get('type')},
                'external_content_authority':'Actual Lean receipts validate external dependencies; migration never recursively hashes or copies link targets'},
            'counts': {'files': sum(not v.get('type') for v in manifest.values()), 'links':sum(bool(v.get('type')) for v in manifest.values()), 'facts': len(list((root / 'fact_graph/facts').glob('*.md'))),
                'current_associations': len(list((root / 'fact_graph/verification').glob('*.json'))),
                'resolved_groups': len(associations), 'unresolved_associations': len(unresolved),
                'tasks': len(list((root / 'tasks').glob('*/task.json'))), 'lean_tasks': len(lean_tasks),
                'paper_tasks': len(paper_tasks), 'tex_sources': sum(n.endswith('.tex') for n in manifest),
                'maintained_lemmas': len(_json(root / '知识整理/引理登记.json').get('lemmas', {})) if (root / '知识整理/引理登记.json').is_file() else 0},
            'associations': associations, 'lean_tasks': lean_tasks, 'paper_tasks': paper_tasks,
            'paper_sources': list(paper_sources or []), 'paper_migration_plan': paper_plan,
            'current_references': references, 'unresolved': unresolved,
            'publication': {'maintenance_window_required': True, 'source_never_written': True}}


def _consumers(target, mapping, nodes):
    """Upgrade active reading helpers while leaving frozen task inputs intact."""
    directory = target / '知识整理'
    changed = []
    for name in ('登记引理.py', '读证明.py', 'README.md'):
        path = directory / name
        if not path.is_file():
            continue
        text = path.read_text(encoding='utf-8')
        new = text.replace('schema_version="2"', 'schema_version="3"').replace("schema_version='2'", "schema_version='3'")
        new = new.replace('"schema_version": "2"', '"schema_version": "3"')
        if name == '登记引理.py':
            from pharos.knowledge.lemma_catalogue import upgrade_reader_source
            new = upgrade_reader_source(new)
        if new != text:
            path.write_text(new, encoding='utf-8')
            changed.append(path.relative_to(target).as_posix())
    for name in ('证明单元.json', '按编号核对.json'):
        path = directory / name
        if not path.is_file():
            continue
        original = _json(path)
        def upgrade(value):
            if isinstance(value, dict):
                return {k: ('3' if k == 'schema_version' and v == '2' else upgrade(v)) for k, v in value.items()}
            if isinstance(value, list):
                return [upgrade(v) for v in value]
            if isinstance(value, str):
                return mapping.get(value, value.replace("schema_version='2'", "schema_version='3'"))
            return value
        data = upgrade(original)
        for fid, fact in data.get('facts', {}).items():
            if fid in nodes:
                fact['blueprint_document'] = nodes[fid]
            rec = fact.get('formal_record') or {}
            if rec.get('association_sha256'):
                archived = f"formal/blueprint/originals/{rec['association_sha256']}.json"
                if (target / archived).is_file():
                    rec['association'] = archived
        path.write_bytes(canonical_bytes(data) + b'\n')
        changed.append(path.relative_to(target).as_posix())
    helper = directory / '查核验.py'
    if helper.is_file():
        helper.write_text('''"""只读查询事实及完整 Lean 声明组。"""
import argparse
import json
import sys
from pathlib import Path
try:
    from pharos.client import Client
except ModuleNotFoundError:
    sys.path.insert(0, "C:/MathTools/Pharos")
    from pharos.client import Client

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids", nargs="*")
    parser.add_argument("--地址", default="http://127.0.0.1:8765")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    facts = json.loads((root / "知识整理/按编号核对.json").read_text(encoding="utf-8"))["facts"]
    client = Client(args.地址, author="知识目录阅读", caller="knowledge-evidence-reader", timeout=600)
    for fid in args.ids or facts:
        if fid not in facts:
            parser.error("找不到事实编号 " + fid)
        labels = client.call("fact_get", {"fact_id":fid, "fields":[], "schema_version":"3",
            "labels":["proved", "freshness", "formal_proof_status", "correspondence_status", "coverage"]})["labels"]
        rows, offset = [], 0
        while True:
            page = client.call("relation_list", {"fact_id":fid, "relation_type":"lean_correspondence",
                "schema_version":"3", "offset":offset, "limit":100})
            rows.extend(page["results"])
            offset = page.get("next_offset")
            if offset is None:
                break
        print(fid, facts[fid]["title"], json.dumps(labels, ensure_ascii=False), sep=" ｜ ")
        for group in rows:
            names = [m["module"] + "." + m["name"] + "@" + m["revision"][:12] for m in group["targets"]]
            print(json.dumps({"group_id":group["group_id"], "relation_id":group["relation_id"],
                "members":names, "coverage":group["coverage"], "freshness":group["freshness"]}, ensure_ascii=False))

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
''', encoding='utf-8')
        changed.append(helper.relative_to(target).as_posix())
    return changed


def _lemma_catalogue(target, origin):
    path = target / '知识整理/引理登记.json'
    if not path.is_file():
        return None
    original = path.read_bytes()
    doc = json.loads(original)
    if doc.get('blueprint_document'):
        from pharos.knowledge.lemma_catalogue import refresh_catalogue
        refresh_catalogue(target)
        return doc['blueprint_document']
    old = f'formal/blueprint/originals/{digest(original)}.json'
    if not (target / old).exists():
        _write(target / old, original)
    relative = 'blueprint/migrated/lemma-catalogue'
    directory = target / relative
    body, bindings = [], {}
    for key, item in doc['lemmas'].items():
        label = 'lemma:' + key
        statement = '\n'.join(x for x in [*(doc['contexts'][c] for c in item.get('contexts', [])),
                                          item.get('assumptions', ''), item.get('conclusion', '')] if x)
        names = item.pop('lean', [])
        body.append('\\begin{declaration}\\label{' + label + '}\\lean{' + ','.join(names) + '}\n' + _tex(statement) + '\n\\end{declaration}\n')
        if item.get('proof') or item.get('uses'):
            uses = [('lemma:' if k in doc['lemmas'] else 'fact:') + k for k in item.get('uses', [])]
            body.append('\\begin{pharosproof}{' + label + '}' + ('\\uses{' + ','.join(uses) + '}' if uses else '') + '\n' + _tex(item.get('proof', '')) + '\n\\end{pharosproof}\n')
        fid = item.get('reuse_fact_id')
        if fid and FactFiles(target).fact_path(fid).is_file():
            fact = FactFiles(target).resolve_fact(fid)
            bindings[label] = {'fact_id': fid, 'fact_content_sha256': fact.revision, 'status': 'candidate',
                'registration_source_sha256': digest(statement.encode('utf-8')),
                'coverage': 'unreviewed', 'basis': {'path': fact.path.relative_to(target).as_posix(), 'sha256': digest(fact.path.read_bytes())}}
        item.pop('reuse_fact_id', None)
        item['blueprint_label'] = label
    referenced_facts = {ref for item in doc['lemmas'].values() for ref in item.get('uses', [])
                        if ref not in doc['lemmas'] and re.fullmatch('[0-9a-f]{16}', ref)}
    for fid in sorted(referenced_facts):
        if not FactFiles(target).fact_path(fid).is_file():
            continue
        fact = FactFiles(target).resolve_fact(fid)
        label = 'fact:' + fid
        body.append('\\begin{declaration}\\label{' + label + '}\\lean{}\n' + _tex(statement_of(fact.text)) + '\n\\end{declaration}\n')
        bindings[label] = {'fact_id': fid, 'fact_content_sha256': fact.revision, 'status': 'candidate', 'coverage': 'exact',
            'migration_origin': 'verbatim_fact_statement',
            'basis': {'path': fact.path.relative_to(target).as_posix(), 'sha256': digest(fact.path.read_bytes())}}
    notes = {k: doc[k] for k in ('contexts', 'deduplication', 'scope', 'uses_meaning', 'validated_examples') if k in doc}
    if notes:
        body.append('\\section*{迁移时原编目说明}\n' + _tex(json.dumps(notes, ensure_ascii=False, indent=2)) + '\n')
    _write(directory / 'content.tex', '\n'.join(body).encode('utf-8'))
    _write(directory / 'common.tex', b'\\newtheorem{declaration}{Declaration}\n\\newenvironment{pharosproof}[1]{\\proof}{\\endproof}\n')
    prefix = '\\documentclass{article}\n\\usepackage{amsthm,amsmath}\n'
    _write(directory / 'web.tex', (prefix + '\\usepackage[thms=declaration]{blueprint}\n\\input{common.tex}\n\\begin{document}\n\\input{content.tex}\n\\end{document}\n').encode())
    _write(directory / 'print.tex', (prefix + '\\newcommand{\\lean}[1]{}\n\\newcommand{\\uses}[1]{}\n\\input{common.tex}\n\\begin{document}\n\\input{content.tex}\n\\end{document}\n').encode())
    entry = relative + '/content.tex'
    manifest = {'schema_version': 1, 'document_id': str(uuid.uuid5(uuid.NAMESPACE_URL, 'pharos-blueprint:' + str(origin) + ':lemma-catalogue')),
                'entry': entry, 'web_entry': relative + '/web.tex', 'print_entry': relative + '/print.tex',
                'primary_proofs': {}, 'fact_bindings': bindings}
    _write(directory / 'content.tex.blueprint.json', manifest)
    doc.update(blueprint_document=entry + '.blueprint.json', source_of_truth='Blueprint source; cached Chinese catalogue fields are derived',
               original_catalogue={'path': old, 'sha256': digest(original)})
    from pharos.knowledge.lemma_catalogue import thin_metadata
    path.write_bytes(canonical_bytes(thin_metadata(doc)) + b'\n')
    return doc['blueprint_document']


def retire_legacy_catalogue_metadata(target):
    """One-time conversion attestation; never replaces current mathematical text."""
    from pharos.blueprint import parse_document
    from pharos.knowledge.lemma_catalogue import _body, refresh_catalogue
    target = Path(target).resolve()
    path = target / '知识整理/引理登记.json'
    metadata = _json(path)
    directory = (target / metadata['blueprint_document']).parent
    printing, common = directory / 'print.tex', directory / 'common.tex'
    proof_macro = '\\newenvironment{pharosproof}[1]{\\proof}{\\endproof}\n'
    print_text = printing.read_bytes().decode('utf-8')
    if proof_macro in print_text:
        print_text = print_text.replace(proof_macro, '', 1)
        common_text = common.read_bytes().decode('utf-8')
        if proof_macro not in common_text:
            common.write_bytes((common_text + '\n' + proof_macro).encode('utf-8'))
        printing.write_bytes(print_text.encode('utf-8'))
    if metadata.get('format') == 2:
        return refresh_catalogue(target)
    original = metadata['original_catalogue']
    raw = (target / original['path']).read_bytes()
    if digest(raw) != original['sha256']:
        raise ValueError('Original catalogue conversion evidence changed')
    legacy = json.loads(raw)
    document = parse_document(target, metadata['blueprint_document'])
    manifest_path = target / metadata['blueprint_document']
    manifest = _json(manifest_path)
    nodes = {n['label']: n for n in document['nodes']}
    for key, old in legacy['lemmas'].items():
        node = nodes.get('lemma:' + key)
        binding = manifest.get('fact_bindings', {}).get('lemma:' + key)
        if node is None or not binding or binding.get('fact_id') != old.get('reuse_fact_id'):
            continue
        old_statement = '\n'.join(x for x in [*(legacy['contexts'][c] for c in old.get('contexts', [])),
                                               old.get('assumptions', ''), old.get('conclusion', '')] if x)
        # Only attest preserved existing identity when the CURRENT source still
        # has the exact original statement. An edit never gets overwritten.
        current_statement = _body(target, node['source'])
        if current_statement == old_statement:
            binding['registration_source_sha256'] = digest(current_statement.encode('utf-8'))
    manifest_path.write_bytes(canonical_bytes(manifest) + b'\n')
    notes = {k: legacy[k] for k in ('contexts', 'deduplication', 'scope', 'uses_meaning', 'validated_examples') if k in legacy}
    entry = target / manifest['entry']
    marker = '\\section*{迁移时原编目说明}'
    current = entry.read_bytes().decode('utf-8')
    if notes and marker not in current:
        entry.write_bytes((current + '\n' + marker + '\n' + _tex(json.dumps(notes, ensure_ascii=False, indent=2)) + '\n').encode('utf-8'))
    return refresh_catalogue(target)


def _validate_documents(target, document_paths):
    from pharos.blueprint import parse_document
    results, unresolved = [], []
    for document in document_paths:
        parsed = parse_document(target, document)
        results.append({'document': document, 'document_id': parsed['document_id'],
                        'document_revision': parsed['document_revision'], 'nodes': len(parsed['nodes'])})
        unresolved.extend({'document': document, **problem} for problem in parsed['problems'])
        # Candidate names that have not yet been resolved to a receipt stay
        # candidates, even when an author supplied a completion marker.
        index = target / f"blueprint/index/{parsed['document_id']}/{parsed['document_revision']}.json"
        data = canonical_bytes(parsed) + b'\n'
        if index.exists():
            if index.read_bytes() != data:
                raise ValueError('Derived index bytes changed for the same document revision')
        else:
            _write(index, data)
    return results, unresolved


def validate(source, target, proposal, expected_generation, *, refresh_conversion=False, reparse_only=False):
    """Reparse the isolated output with the final parser without recopying data."""
    from pharos.blueprint import parse_document
    source, target = Path(source).resolve(), Path(target).resolve()
    _draft_target(target)
    if source == target or target.is_relative_to(source) or source.is_relative_to(target):
        raise ValueError('Validation target must be isolated from source')
    marker = target / 'blueprint/migration.json'
    summary = _json(marker)
    if summary['input_generation'] != expected_generation or proposal['input_generation'] != expected_generation:
        raise ValueError('Validation requires the exact migrated input generation')
    if Path(proposal['source']).resolve() != source:
        raise ValueError('Validation source differs from the reviewed plan')
    if reparse_only:
        inputs, actual = proposal['files'], expected_generation
    else:
        inputs, actual = generation(source)
        if actual != expected_generation:
            raise ValueError('Source generation changed; inventory again')
    lost = [name for name, entry in inputs.items() if name.startswith('fact_graph/facts/') and
            (not (target / name).is_file() or digest((target / name).read_bytes()) != entry['sha256'])]
    if lost:
        raise ValueError('Original mathematical facts differ: ' + ', '.join(lost))
    if refresh_conversion:
        catalogue_path = target / '知识整理/引理登记.json'
        if catalogue_path.is_file():
            retire_legacy_catalogue_metadata(target)
            _consumers(target, summary['relation_id_map'], summary['node_manifests'])
        if proposal.get('paper_sources'):
            from pharos.orchestration.paper_migration import migrate_paper_sources
            summary['paper_migration'] = migrate_paper_sources(source, target, sources=proposal['paper_sources'],
                task_ids=[t['task_id'] for t in proposal['paper_tasks']])
    paths = list(summary['node_manifests'].values())
    if summary.get('lemma_document'):
        paths.append(summary['lemma_document'])
    current, problems = _validate_documents(target, paths)
    summary['parsed_documents'] = current
    for document in (summary.get('paper_migration') or {}).get('documents', []):
        parsed = parse_document(target, document['manifest'])
        document['document_revision'] = parsed['document_revision']
        document['nodes'] = parsed['nodes']
        document['parser_problems'] = parsed['problems']
        document['parser_unresolved'] = parsed['unresolved']
        document['unresolved'] = document.get('conversion_unresolved', []) + parsed['problems']
        document['status'] = 'unresolved' if document['unresolved'] else 'converted_pending_independent_review'
    paper = summary.get('paper_migration')
    if paper:
        paper['unresolved'] = [u for u in paper.get('unresolved', []) if 'task_id' in u]
        paper['unresolved'].extend(u for document in paper['documents'] for u in document['unresolved'])
    summary['unresolved'] = proposal.get('unresolved', []) + problems + (paper.get('unresolved', []) if paper else [])
    if summary.get('lemma_document'):
        path = target / '知识整理/引理登记.json'
        catalogue = _json(path)
        catalogue['blueprint_document_revision'] = next(d['document_revision'] for d in current if d['document'] == summary['lemma_document'])
        path.write_bytes(canonical_bytes(catalogue) + b'\n')
    summary['validation'] = {'input_generation': actual, 'facts_identical': summary['counts']['facts'],
        'current_full_input_generation_rechecked': not reparse_only,
        'mathematical_facts_deleted': 0, 'research_documents': current, 'parser_problems': problems,
        'source_write_protection': 'Requires stopped-writer maintenance window for production publication',
        'scope': 'Real native parser and original bytes; no Lean compilation or independent new mathematical review'}
    if reparse_only:
        summary['output_manifest_sha256'] = None
        summary['needs_final_manifest_reconciliation'] = True
    else:
        output, _ = generation(target)
        output.pop('blueprint/migration.json', None)
        summary['output_manifest_sha256'] = digest(canonical_bytes(output))
        summary['needs_final_manifest_reconciliation'] = False
    temporary = marker.with_suffix('.json.tmp-' + uuid.uuid4().hex)
    _write(temporary, summary)
    os.replace(temporary, marker)
    return summary['validation']


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = value if isinstance(value, bytes) else canonical_bytes(value) + b'\n'
    with path.open('xb') as handle:
        handle.write(data)


def _tex(text):
    return literal_tex(text)


def _node(target, item, origin):
    fid = item['fact_id']
    fact = FactFiles(target).resolve_fact(fid, allow_revoked=True)
    directory = target / 'blueprint/migrated' / fid
    entry = f'blueprint/migrated/{fid}/content.tex'
    label = 'fact:' + fid
    body = ('\\begin{declaration}\\label{' + label + '}\\lean{' + ','.join(m['name'] for m in item.get('members', [])) + '}\n'
            + _tex(statement_of(fact.text)) + '\n\\end{declaration}\n')
    _write(directory / 'content.tex', body.encode('utf-8'))
    _write(directory / 'common.tex', b'\\newtheorem{declaration}{Declaration}\n')
    prefix = '\\documentclass{article}\n\\usepackage{amsthm,amsmath}\n'
    _write(directory / 'web.tex', (prefix + '\\usepackage[thms=declaration]{blueprint}\n\\input{common.tex}\n\\begin{document}\n\\input{content.tex}\n\\end{document}\n').encode())
    _write(directory / 'print.tex', (prefix + '\\newcommand{\\lean}[1]{}\n\\input{common.tex}\n\\begin{document}\n\\input{content.tex}\n\\end{document}\n').encode())
    manifest = {'schema_version': 1, 'document_id': str(uuid.uuid5(uuid.NAMESPACE_URL, 'pharos-blueprint:' + str(origin) + ':' + fid)),
                'entry': entry, 'web_entry': entry.replace('content.tex', 'web.tex'),
                'print_entry': entry.replace('content.tex', 'print.tex'), 'primary_proofs': {},
                'fact_bindings': {label: {'fact_id': fid, 'fact_content_sha256': fact.revision,
                    'status': 'candidate', 'coverage': 'exact',
                    'basis': {'path': fact.path.relative_to(target).as_posix(), 'sha256': digest(fact.path.read_bytes())},
                    'migration_origin': 'verbatim_fact_statement', 'note': 'Original fact source; new TeX scope has not inherited an earlier Lean review'}}}
    _write(directory / 'content.tex.blueprint.json', manifest)
    return entry + '.blueprint.json'


def assert_publication_protection(guard, source, expected_generation):
    """Assert a publisher-owned, continuously held write-exclusion window.

    The publisher must deny and drain ALL service, task and direct filesystem
    writers before final fingerprinting, and retain that protection through
    rename. A JSON flag, process stop request or atomic rename is not protection.
    guard.assert_held(source=Path, expected_generation=str) must raise if that
    real exclusion is absent/lost. guard.abort(reason=str, staging=Path) records
    the rejected publication. This converter does not implement the service lock.
    """
    if guard is not None:
        guard.assert_held(source=source, expected_generation=expected_generation)


def publish_staging(staging, target, *, source, expected_generation, guard):
    """Publisher hook; guard=None is permitted only for an isolated draft copy."""
    assert_publication_protection(guard, source, expected_generation)
    _draft_target(target)
    staging.rename(target)


def apply(source, target, proposal, expected_generation, *, publication_guard=None, link_installer=None):
    source, target = Path(source).resolve(), Path(target).resolve()
    _draft_target(target)
    if source == target or target.is_relative_to(source) or source.is_relative_to(target):
        raise ValueError('Migration target must be isolated from source')
    if proposal['input_generation'] != expected_generation or Path(proposal['source']).resolve() != source:
        raise ValueError('Expected input generation differs from the reviewed plan')
    links = {n:v for n,v in proposal['files'].items() if v.get('type') in ('external_link','internal_link')}
    if links and link_installer is None:
        raise ValueError('This plan contains links; a publisher-owned link_installer is required. Never copy external target trees')
    assert_publication_protection(publication_guard, source, expected_generation)
    current, actual = generation(source)
    if actual != expected_generation or current != proposal['files']:
        raise ValueError('Source generation changed; inventory again')
    marker = target / 'blueprint/migration.json'
    if marker.is_file() and _json(marker).get('input_generation') == expected_generation:
        completed = _json(marker)
        current_output, _ = generation(target)
        current_output.pop('blueprint/migration.json', None)
        if digest(canonical_bytes(current_output)) != completed.get('output_manifest_sha256'):
            raise ValueError('Completed target changed; refusing an idempotent success')
        return {'status': 'already_applied', 'target': str(target), 'input_generation': expected_generation}
    if target.exists():
        raise ValueError('Target exists without this completed migration; use a fresh isolated target')
    staging = target.with_name(target.name + '.staging-' + uuid.uuid4().hex)
    staging.mkdir(parents=True)
    try:
        for name, entry in proposal['files'].items():
            if entry.get('type') in ('external_link','internal_link'):
                continue
            dest = staging / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / name, dest)
        for name, entry in links.items():
            # The publisher recreates the exact symbolic link/junction. It must
            # never copy or build the target Mathlib/packages tree.
            link_installer(staging=staging, relative_path=name, entry=entry)
            installed = staging / name
            if not _is_link(installed) or _link_record(staging, installed) != entry:
                raise ValueError('The external attachment was not recreated as the planned link: ' + name)
        copied, copied_generation = generation(staging)
        if copied_generation != expected_generation:
            raise ValueError('Source changed while copying; unpublished staging retained')
        mapping, nodes = {}, {}
        for item in proposal['associations']:
            nodes[item['fact_id']] = _node(staging, item, source)
            original_bytes = (source / item['path']).read_bytes()
            archived = f"formal/blueprint/originals/{digest(original_bytes)}.json"
            if not (staging / archived).exists():
                _write(staging / archived, original_bytes)
            record = item['record']
            corr = dict(record.get('correspondence') or {})
            if item['locations'].get('review_file'):
                corr['review_file'] = item['locations']['review_file']
            group = {'record_format_version': 1, 'group_id': item['group_id'], 'fact_id': item['fact_id'],
                     'fact_content_sha256': item['fact_content_sha256'], 'members': item['members'],
                     'source_scopes': [], 'source_documents': [], 'evidence_scope': 'original_material',
                     'correspondence': corr, 'original_review_bindings': review_bindings(record),
                     'provenance': {'kind': 'format_migration', 'original_association': archived,
                         'original_association_sha256': digest(original_bytes), 'origin_root': str(source)},
                     'migration_node': nodes[item['fact_id']]}
            data = canonical_bytes(group) + b'\n'
            revision = digest(data)
            _write(staging / f"formal/blueprint/groups/{item['group_id']}/{revision}.json", data)
            mapping[f"2/lean_correspondence/{item['fact_id']}/{item['sha256']}"] = f"3/lean_correspondence/{item['group_id']}/{revision}"
        # Relocated receipt exports retain their exact original association and
        # origin paths; new indices never pretend that copied bytes were rerun.
        for path in sorted((staging / 'fact_graph/lean_dependencies').glob('*.json')):
            original_bytes = path.read_bytes()
            locator = json.loads(original_bytes)
            if locator.get('archive'):
                continue
            archived = f'formal/blueprint/originals/{digest(original_bytes)}.json'
            if not (staging / archived).exists():
                _write(staging / archived, original_bytes)
            locator.update(schema_version=3, archive={'record_file': archived, 'record_sha256': digest(original_bytes), 'origin_root': str(source)})
            path.write_bytes(canonical_bytes(locator) + b'\n')
        unresolved = list(proposal['unresolved'])
        for item in unresolved:
            if item.get('fact_id') and FactFiles(staging).fact_path(item['fact_id']).is_file():
                nodes[item['fact_id']] = _node(staging, item, source)
        # Old active associations retire; exact originals remain evidence.
        for path in (staging / 'fact_graph/verification').glob('*.json'):
            data = path.read_bytes()
            archived = staging / f'formal/blueprint/originals/{digest(data)}.json'
            if not archived.exists():
                _write(archived, data)
            path.unlink()
        lemma_document = _lemma_catalogue(staging, source)
        upgraded_consumers = _consumers(staging, mapping, nodes)
        paper_migration = None
        if proposal.get('paper_sources'):
            from pharos.orchestration.paper_migration import migrate_paper_sources
            paper_migration = migrate_paper_sources(source, staging, sources=proposal['paper_sources'],
                task_ids=[t['task_id'] for t in proposal['paper_tasks']])
            unresolved.extend(paper_migration['unresolved'])
        document_paths = [*nodes.values(), *([lemma_document] if lemma_document else [])]
        parsed_documents, parser_unresolved = _validate_documents(staging, document_paths)
        unresolved.extend(parser_unresolved)
        if lemma_document:
            catalogue_path = staging / '知识整理/引理登记.json'
            catalogue = _json(catalogue_path)
            catalogue['blueprint_document_revision'] = next(d['document_revision'] for d in parsed_documents if d['document'] == lemma_document)
            catalogue_path.write_bytes(canonical_bytes(catalogue) + b'\n')
        summary = {'migration_format_version': 1, 'knowledge_schema_version': '3', 'input_generation': expected_generation,
            'source': str(source), 'counts': proposal['counts'], 'node_manifests': nodes, 'relation_id_map': mapping,
            'unresolved': unresolved, 'paper_tasks': proposal['paper_tasks'], 'lean_tasks': proposal['lean_tasks'],
            'maintenance_window_required': True, 'mathematical_facts_deleted': 0,
            'upgraded_consumers': upgraded_consumers,
            'lemma_document': lemma_document,
            'parsed_documents': parsed_documents,
            'paper_migration': paper_migration,
            'publication_protection': {'mode': 'external_write_exclusion' if publication_guard else 'isolated_draft_only',
                'external_guard_required_for_production': True,
                'atomic_rename_is_not_write_protection': True},
            'new_scope_inherits_old_review': False}
        output_manifest, _ = generation(staging)
        summary['output_manifest_sha256'] = digest(canonical_bytes(output_manifest))
        _write(staging / 'blueprint/migration.json', summary)
        assert_publication_protection(publication_guard, source, expected_generation)
        final, final_generation = generation(source)
        if final_generation != expected_generation:
            raise ValueError('Source changed before publication; unpublished staging retained')
        # Same-volume rename: an interruption exposes either no target or the
        # completed isolated generation, never a partially filled target.
        publish_staging(staging, target, source=source, expected_generation=expected_generation, guard=publication_guard)
        return {'status': 'applied_isolated', 'target': str(target), **summary}
    except BaseException as exc:
        if publication_guard is not None:
            publication_guard.abort(reason=str(exc), staging=staging)
        # Leave staging for inspection. Never remove an unverified directory.
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('plan', 'dry-run', 'apply', 'validate'))
    parser.add_argument('--source', required=True)
    parser.add_argument('--plan', required=True)
    parser.add_argument('--target')
    parser.add_argument('--expected-generation')
    parser.add_argument('--paper-source', action='append', default=[])
    parser.add_argument('--refresh-conversion', action='store_true')
    parser.add_argument('--reparse-only', action='store_true', help='Rebuild small document views without claiming a fresh whole-input generation check')
    args = parser.parse_args()
    if args.operation in ('plan', 'dry-run'):
        result = plan(args.source, paper_sources=args.paper_source)
        _write(Path(args.plan), result)
        print(json.dumps({k: result[k] for k in ('input_generation', 'counts', 'unresolved', 'publication')}, ensure_ascii=False, indent=2))
    else:
        if not args.target or not args.expected_generation:
            parser.error('apply requires --target and --expected-generation')
        operation = validate if args.operation == 'validate' else apply
        extra = ({'refresh_conversion': args.refresh_conversion, 'reparse_only': args.reparse_only}
                 if args.operation == 'validate' else {'link_installer': install_planned_link})
        result = operation(args.source, args.target, _json(Path(args.plan)), args.expected_generation, **extra)
        print(json.dumps({k: result[k] for k in ('status', 'target', 'input_generation', 'counts', 'unresolved',
            'facts_identical', 'current_full_input_generation_rechecked', 'parser_problems') if k in result}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
