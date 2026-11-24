"""Schema 3 tests. Receipt fixtures here exercise readers, not real Lean."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pytest
from pharos.blueprint.identity import canonical_bytes, correspondence_group_id
from pharos.core import FactGraph
from pharos.core.factgraph import fact_content_digest
from pharos.knowledge import groups
from pharos.knowledge.catalog import get_catalog
from pharos.knowledge.relations import get_relation, list_relations


def put(root, name, value):
    data = canonical_bytes(value)
    sha = hashlib.sha256(data).hexdigest()
    path = root / name.replace('{sha}', sha)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path.relative_to(root).as_posix(), sha


def group_fixture(root, monkeypatch):
    fid = FactGraph(root).add(author='fixture', statement='A and B', proof='Given')
    members = [{'module': 'M', 'name': name, 'revision': str(i) * 64, 'graph_id': str(i) * 24,
                'receipt_sha256': str(i) * 64, 'receipt_file': f'formal/r{i}.json',
                'source': f'lean/M{i}.lean', 'source_sha256': str(i) * 64} for i, name in [(1, 'M.a'), (2, 'M.b')]]
    for member in members:
        path = root / member['source']
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('theorem ' + member['name'] + ' : True := by trivial\n', encoding='utf-8')
        member['source_sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
        _, sha = put(root, member['receipt_file'], {'status': 'verified', 'checked_at': 'original-date', 'theorem': member['name']})
        member['receipt_sha256'] = sha
    def snapshot(root, gid, **kwargs):
        m = next(m for m in members if m['graph_id'] == gid)
        node = {'name': m['name'], 'module': 'M', 'has_proof': True, 'revision': m['revision']}
        return m, m, {'checked_at': 'original-date', 'status': 'verified'}, {'nodes': [node]}
    monkeypatch.setattr(groups.formal, 'read_snapshot', snapshot)
    monkeypatch.setattr(groups.formal, '_declaration_identity', lambda r, l, rec, n: ('M', n['revision']))
    monkeypatch.setattr(groups.formal, '_formal_status', lambda *a: {'status': 'verified', 'freshness': 'valid'})
    sha = fact_content_digest(FactGraph(root).get_raw(fid))
    record = {'record_format_version': 1, 'group_id': correspondence_group_id(fid, sha, members),
              'fact_id': fid, 'fact_content_sha256': sha, 'members': members, 'source_scopes': []}
    return fid, record


def reviewed(root, record, accepted):
    response = {'verdict': 'correct' if accepted else 'incorrect', 'verification_report': {
        'summary': 'whole group', 'critical_errors': [], 'gaps': []}}
    review = {'bindings': groups.review_bindings(record), 'coverage': 'exact', 'response': response}
    path, sha = put(root, 'formal/reviews/{sha}.json', review)
    out = {**record, 'correspondence': {'coverage': 'exact', 'review_file': path, 'review_sha256': sha}}
    _, revision = put(root, f"formal/blueprint/groups/{record['group_id']}/{{sha}}.json", out)
    return revision


def test_group_relation_freezes_complete_members_and_review_version(tmp_path, monkeypatch):
    fid, record = group_fixture(tmp_path, monkeypatch)
    old = reviewed(tmp_path, record, True)
    rid = f"3/lean_correspondence/{record['group_id']}/{old}"
    first = get_relation(tmp_path, rid, labels=['exact'])
    assert 'target' not in first and len(first['targets']) == 2 and first['labels']['exact']
    new = reviewed(tmp_path, record, False)
    assert old != new
    assert get_relation(tmp_path, rid, labels=['exact']) == first
    info = groups.fact_verification(tmp_path, fid)
    assert len(info['groups']) == 1 and len(info['groups'][0]['review_records']) == 2
    assert info['proof_status'] == 'unconfirmed' and info['correspondence_status'] == 'pending'
    page = list_relations(tmp_path, fid, 'lean_correspondence', limit=1)
    assert len(page['results'][0]['targets']) == 2 and page['next_offset'] == 1
    assert correspondence_group_id(fid, record['fact_content_sha256'], list(reversed(record['members']))) == record['group_id']


def test_member_location_tampering_is_rejected(tmp_path, monkeypatch):
    fid, record = group_fixture(tmp_path, monkeypatch)
    revision = reviewed(tmp_path, record, True)
    original = groups.formal.read_snapshot
    def tampered(root, gid, **kwargs):
        loc, raw, receipt, graph = original(root, gid)
        return {**loc, 'source': 'lean/other.lean'}, raw, receipt, graph
    monkeypatch.setattr(groups.formal, 'read_snapshot', tampered)
    with pytest.raises(ValueError, match='location'):
        groups.read_group_record(tmp_path, record['group_id'], revision)


def test_group_summary_never_extends_a_verdict_to_an_unreviewed_scope():
    reviewed_scope = [{'node_id': 'A', 'stage': 'statement'}]
    pending_scope = [{'node_id': 'B', 'stage': 'proof', 'proof_id': 'pb'}]
    common = {'group_id': 'group', 'freshness': 'valid', 'level': 'lean', 'proof_status': 'verified'}
    accepted = {**common, 'record_revision': 'review-A', 'source_scopes': reviewed_scope,
                'correspondence_status': 'matched', 'coverage': 'exact'}
    pending = {**common, 'record_revision': 'pending-B', 'source_scopes': pending_scope,
               'correspondence_status': 'not_reviewed', 'coverage': 'unreviewed'}
    row = groups._merge_infos([accepted, pending])[0]
    assert row['source_scopes'] == reviewed_scope
    assert row['correspondence_status'] == 'matched'
    assert row['source_scope_reviews'][1]['source_scopes'] == pending_scope
    assert row['source_scope_reviews'][1]['correspondence_status'] == 'not_reviewed'


def test_changed_document_keeps_fact_evidence_but_never_confirms_the_new_node(tmp_path, monkeypatch):
    import pharos.blueprint
    fid, record = group_fixture(tmp_path, monkeypatch)
    document_id = '00000000-0000-0000-0000-000000000001'
    old_node = 'bp/' + document_id + '/' + '1' * 64 + '/A'
    new_node = 'bp/' + document_id + '/' + '2' * 64 + '/A'
    record['source_scopes'] = [{'document':'content.tex.blueprint.json', 'node_id':old_node, 'stage':'statement'}]
    record['source_documents'] = [{'document':'content.tex.blueprint.json', 'document_id':document_id,
                                   'document_revision':'1' * 64, 'files':[]}]
    revision = reviewed(tmp_path, record, True)
    original = groups.read_group_record(tmp_path, record['group_id'], revision)
    info = groups.group_info(tmp_path, original)
    assert info['freshness'] == 'valid' and info['proof_status'] == 'verified'
    assert info['source_scopes'][0]['node_id'] == old_node
    assert info['source_scope_versions'][0]['status'] == 'not_checked'
    assert info['source_scope_versions'][0]['current_confirmation'] is False
    rid = f"3/lean_correspondence/{record['group_id']}/{revision}"
    row = get_relation(tmp_path, rid, labels=['exact'])
    assert row['labels']['exact'] and row['source_scopes'][0]['node_id'] == old_node
    monkeypatch.setattr(pharos.blueprint, 'parse_document',
                        lambda *a: pytest.fail('A knowledge query must not parse an editable document'))
    assert groups.fact_verification(tmp_path, fid)['source_scope_versions'] == info['source_scope_versions']
    assert get_relation(tmp_path, rid, labels=['exact']) == row
    current = groups.group_info(tmp_path, original, source_node={
        'node_id': new_node, 'document': record['source_scopes'][0]['document']})
    assert current['source_scope_versions'][0]['status'] == 'historical'
    assert current['source_scope_versions'][0]['current_confirmation'] is False


def test_old_proof_scope_does_not_confirm_its_text_proof_route(tmp_path, monkeypatch):
    _, record = group_fixture(tmp_path, monkeypatch)
    document = 'paper.tex.blueprint.json'
    document_id = '00000000-0000-0000-0000-000000000001'
    node_id = 'bp/' + document_id + '/' + '1' * 64 + '/proof'
    record['source_scopes'] = [{'document': document, 'node_id': node_id, 'stage': 'proof', 'proof_id': 'P'}]
    record['source_documents'] = [{'document': document, 'document_id': document_id,
                                   'document_revision': '1' * 64, 'files': []}]
    revision = reviewed(tmp_path, record, True)
    old = groups.read_group_record(tmp_path, record['group_id'], revision)
    info = groups.group_info(tmp_path, old, source_node={
        'document': document, 'node_id': node_id, 'proofs': [{
            'proof_id': 'P', 'target_node_id': node_id, 'lean_candidates': [{'name': m['name']} for m in record['members']]
        }]})
    assert info['coverage'] == 'exact' and info['proof_status'] == 'verified'
    scope = info['source_scope_versions'][0]
    assert scope['status'] == 'current' and scope['current_confirmation'] is False


def test_frozen_document_revision_is_checked_against_parser_manifest_and_files(tmp_path, monkeypatch):
    from pharos.blueprint.identity import node_id
    fid, record = group_fixture(tmp_path, monkeypatch)
    raw = b'\\begin{declaration}\\label{A}Text\\end{declaration}'
    sha = hashlib.sha256(raw).hexdigest()
    frozen = tmp_path / 'formal/blueprint/snapshots' / sha
    frozen.parent.mkdir(parents=True)
    frozen.write_bytes(raw)
    document_id = '00000000-0000-0000-0000-000000000002'
    manifest, parser = {'document_id':document_id, 'schema_version':1}, {'id':'fixture-parser'}
    files = [{'path':'content.tex', 'sha256':sha, 'snapshot_path':frozen.relative_to(tmp_path).as_posix()}]
    payload = {'manifest':manifest, 'parser':parser, 'files':[{'path':'content.tex','sha256':sha}]}
    revision = hashlib.sha256(canonical_bytes(payload)).hexdigest()
    nid = node_id(document_id, revision, 'A')
    source = {'path':'content.tex','start':0,'end':len(raw),'content_sha256':sha}
    record['source_documents'] = [{'document':'content.tex.blueprint.json','document_id':document_id,
        'document_revision':revision,'manifest':manifest,'parser':parser,'files':files,
        'nodes':[{'node_id':nid,'label':'A','source':source,'proofs':[]}]}]
    record['source_scopes'] = [{'document':'content.tex.blueprint.json','node_id':nid,'stage':'statement'}]
    first = reviewed(tmp_path, record, True)
    assert groups.read_group_record(tmp_path, record['group_id'], first)['_source_scope_integrity']['content.tex.blueprint.json']['status'] == 'verified'
    parser['id'] = 'forged-parser'
    altered = reviewed(tmp_path, record, True)
    with pytest.raises(ValueError, match='manifest/parser/files'):
        groups.read_group_record(tmp_path, record['group_id'], altered)


def test_formal_status_does_not_require_a_chinese_review_file(tmp_path, monkeypatch):
    fid, record = group_fixture(tmp_path, monkeypatch)
    revision = reviewed(tmp_path, record, True)
    selected = groups.read_group_record(tmp_path, record['group_id'], revision)
    (tmp_path / selected['correspondence']['review_file']).unlink()
    assert groups.fact_verification(tmp_path, fid, include_review=False)['formal_proof_status'] == 'verified'
    assert groups.fact_verification(tmp_path, fid)['freshness'] == 'stale'


def test_schema3_and_plain_fact_need_no_blueprint_or_lean(tmp_path, monkeypatch):
    assert get_catalog().version == '3'
    with pytest.raises(ValueError, match='migration'):
        get_catalog('2')
    fid = FactGraph(tmp_path).add(author='fixture', statement='普通数学事实', proof='直接证明')
    monkeypatch.setattr(groups.formal, 'read_snapshot', lambda *a: pytest.fail('ordinary fact compiled'))
    assert groups.fact_verification(tmp_path, fid)['freshness'] == 'not_checked'


def migration():
    path = Path(__file__).resolve().parents[2] / 'scripts/migrate-blueprint.py'
    spec = importlib.util.spec_from_file_location('blueprint_migration', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_isolated_migration_generation_checks_idempotency_and_no_fact_loss(tmp_path):
    tool = migration()
    source, target = tmp_path / 'source', tmp_path / 'target'
    fid = FactGraph(source).add(author='fixture', statement='原命题', proof='原证明')
    original = FactGraph(source).get_raw(fid)
    proposal = tool.plan(source)
    tool.apply(source, target, proposal, proposal['input_generation'])
    assert FactGraph(target).get_raw(fid) == original
    assert tool.apply(source, target, proposal, proposal['input_generation'])['status'] == 'already_applied'
    (source / 'new.txt').write_text('concurrent addition')
    with pytest.raises(ValueError, match='generation changed'):
        tool.apply(source, tmp_path / 'drifted', proposal, proposal['input_generation'])
    assert FactGraph(source).get_raw(fid) == original


def test_migration_interruption_and_final_concurrent_addition_never_publish(tmp_path, monkeypatch):
    tool = migration()
    source = tmp_path / 'source'
    fid = FactGraph(source).add(author='fixture', statement='Original', proof='Proof')
    proposal = tool.plan(source)
    original_copy = tool.shutil.copyfile
    def interrupted(*args, **kwargs):
        original_copy(*args, **kwargs)
        raise InterruptedError('simulated interruption')
    with monkeypatch.context() as ctx:
        ctx.setattr(tool.shutil, 'copyfile', interrupted)
        with pytest.raises(InterruptedError):
            tool.apply(source, tmp_path / 'interrupted', proposal, proposal['input_generation'])
    assert not (tmp_path / 'interrupted').exists()
    original_generation = tool.generation
    source_calls = []
    def concurrent(root):
        if Path(root) == source:
            source_calls.append(1)
            if len(source_calls) == 2:
                (source / 'arrived.txt').write_text('new original')
        return original_generation(root)
    monkeypatch.setattr(tool, 'generation', concurrent)
    with pytest.raises(ValueError, match='before publication'):
        tool.apply(source, tmp_path / 'concurrent', proposal, proposal['input_generation'])
    assert not (tmp_path / 'concurrent').exists()
    assert FactGraph(source).get_raw(fid)


def test_lost_publication_protection_after_final_hash_aborts_before_rename(tmp_path, monkeypatch):
    tool = migration()
    source, target = tmp_path / 'source', tmp_path / 'published'
    FactGraph(source).add(author='fixture', statement='Original', proof='Proof')
    proposal = tool.plan(source)
    class Guard:
        held = True
        aborted = False
        def assert_held(self, *, source, expected_generation):
            if not self.held:
                raise ValueError('Write-exclusion window was lost')
        def abort(self, *, reason, staging):
            self.aborted = True
    guard, original = Guard(), tool.generation
    calls = []
    def generation(root):
        result = original(root)
        if Path(root) == source:
            calls.append(1)
            if len(calls) == 2:
                # This mutation happens AFTER the last full fingerprint, in the
                # gap before rename; the fingerprint itself cannot detect it.
                (source / 'late-original.txt').write_text('new original')
                guard.held = False
        return result
    monkeypatch.setattr(tool, 'generation', generation)
    with pytest.raises(ValueError, match='window was lost'):
        tool.apply(source, target, proposal, proposal['input_generation'], publication_guard=guard)
    assert guard.aborted and not target.exists()
    assert (source / 'late-original.txt').read_text() == 'new original'


def test_protected_window_blocks_a_writer_in_the_hash_to_rename_gap(tmp_path, monkeypatch):
    tool = migration()
    source, target = tmp_path / 'source', tmp_path / 'published'
    FactGraph(source).add(author='fixture', statement='Original', proof='Proof')
    proposal = tool.plan(source)
    class Guard:
        def assert_held(self, **kwargs):
            pass
        def write(self):
            raise PermissionError('Writer denied by simulated maintenance protection')
        def abort(self, **kwargs):
            pytest.fail('Protected publication unexpectedly aborted')
    guard, publish = Guard(), tool.publish_staging
    def attempted_write(staging, target, **kwargs):
        with pytest.raises(PermissionError, match='Writer denied'):
            guard.write()
        publish(staging, target, **kwargs)
    monkeypatch.setattr(tool, 'publish_staging', attempted_write)
    tool.apply(source, target, proposal, proposal['input_generation'], publication_guard=guard)
    assert target.is_dir()


def test_inventory_bounds_external_package_links_and_keeps_owned_configuration(tmp_path, monkeypatch):
    import os
    from pharos import publication_inventory
    tool = migration()
    source = tmp_path / 'source'
    packages = source / 'lean/.lake/packages'
    dependencies = tmp_path / 'dependencies'
    external = dependencies / '.lake/packages'
    (external / 'mathlib').mkdir(parents=True)
    (external / 'mathlib/not-a-project-input.olean').write_text('external library')
    monkeypatch.setattr(publication_inventory, 'LEAN_DEPENDENCIES', dependencies)
    link = {'type':'external_link', 'link_kind':'junction' if os.name == 'nt' else 'symlink',
            'target':os.path.normcase(str(external))}
    source.mkdir()
    tool.install_planned_link(staging=source, relative_path='lean/.lake/packages', entry=link)
    for name in ('lean-toolchain', 'lakefile.toml', 'lake-manifest.json'):
        (source / 'lean' / name).write_text('owned configuration')
    build = source / 'lean/.lake/build/lib/Own.olean'
    build.parent.mkdir(parents=True)
    build.write_text('owned output')
    proposal = tool.plan(source)
    assert proposal['files']['lean/.lake/packages'] == link
    assert not any('not-a-project-input' in p for p in proposal['files'])
    assert 'lean/lakefile.toml' in proposal['inventory_groups']['managed_project_inputs']
    assert proposal['inventory_groups']['owned_build_artifacts'] == ['lean/.lake/build/lib/Own.olean']
    with pytest.raises(ValueError, match='link_installer'):
        tool.apply(source, tmp_path / 'target', proposal, proposal['input_generation'])
    def fake_copy(staging, relative_path, entry):
        (staging / relative_path).mkdir(parents=True)
    with pytest.raises(ValueError, match='not recreated as the planned link'):
        tool.apply(source, tmp_path / 'not-a-link', proposal, proposal['input_generation'], link_installer=fake_copy)


def test_registration_view_ignores_editable_json_prose_and_uses_exact_source(tmp_path):
    from pharos.knowledge.lemma_catalogue import derive_catalogue, thin_metadata
    from pharos.knowledge.blueprint import literal_tex
    text = '\\begin{declaration}\\label{lemma:A}\\lean{Demo.a}\n' + literal_tex('真实上下文\n真实结论 $x$') + '\n\\end{declaration}'
    path = tmp_path / 'content.tex'
    path.write_bytes(text.encode('utf-8'))
    source = {'path':'content.tex', 'start':0, 'end':len(path.read_bytes()), 'content_sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
    metadata = {'contexts':{'C':'forged'}, 'lemmas':{'A':{'blueprint_label':'lemma:A', 'title':'A', 'proof':'forged', 'uses':['forged']}}}
    view = {'document_revision':'version', 'problems':[], 'manifest':{}, 'nodes':[
        {'label':'lemma:A', 'node_id':'node-A', 'source':source, 'proofs':[], 'lean_candidates':[{'name':'Demo.a'}]}]}
    derived = derive_catalogue(tmp_path, metadata, view)
    assert derived['lemmas']['A']['statement'] == '真实上下文\n真实结论 $x$'
    assert derived['lemmas']['A']['proof'] == '' and derived['lemmas']['A']['uses'] == []
    thin = thin_metadata(derived)
    assert 'contexts' not in thin and set(thin['lemmas']['A']) == {'blueprint_label','title'}
    fid = FactGraph(tmp_path).add(author='fixture', statement='真实上下文\n真实结论 $x$', proof='原收录证明')
    view['nodes'][0]['fact_binding'] = {'fact_id':fid,
        'fact_content_sha256':fact_content_digest(FactGraph(tmp_path).get_raw(fid)),
        'registration_source_sha256':hashlib.sha256('真实上下文\n真实结论 $x$'.encode('utf-8')).hexdigest()}
    assert derive_catalogue(tmp_path, metadata, view)['lemmas']['A']['reuse_fact_id'] == fid
    changed = path.read_bytes().replace('真实结论'.encode('utf-8'), '不同结论'.encode('utf-8'))
    path.write_bytes(changed)
    source.update(end=len(changed), content_sha256=hashlib.sha256(changed).hexdigest())
    assert 'reuse_fact_id' not in derive_catalogue(tmp_path, metadata, view)['lemmas']['A']


@pytest.mark.skipif(not os.environ.get('PHAROS_BLUEPRINT_PYTHON'), reason='native parser environment not configured')
def test_catalogue_refresh_preserves_source_edits_and_derives_proof_dependencies(tmp_path):
    from pharos.blueprint import parse_document
    from pharos.knowledge.lemma_catalogue import derive_catalogue, refresh_catalogue
    tool = migration()
    path = tmp_path / '知识整理/引理登记.json'
    path.parent.mkdir()
    old = {'stage':'可提交', 'contexts':{'C':'原上下文'}, 'corpus':{}, 'native':{}, 'lemmas':{
        'A':{'contexts':['C'], 'assumptions':'原假设', 'conclusion':'原结论A', 'proof':'原证明A', 'uses':[], 'lean':['Demo.a']},
        'B':{'contexts':['C'], 'assumptions':'', 'conclusion':'原结论B', 'proof':'原证明B，由 {A}。', 'uses':['A'], 'lean':['Demo.b']}}}
    path.write_bytes(canonical_bytes(old))
    document = tool._lemma_catalogue(tmp_path, tmp_path)
    metadata = json.loads(path.read_bytes())
    parsed = parse_document(tmp_path, document)
    derived = derive_catalogue(tmp_path, metadata, parsed)
    assert derived['lemmas']['B']['uses'] == ['A']
    source_path = tmp_path / parsed['manifest']['entry']
    updated = source_path.read_bytes().decode('utf-8').replace('原结论B','改写结论B').replace('原证明B','改写证明B').replace(r'\uses{lemma:A}', '')
    source_path.write_bytes(updated.encode('utf-8'))
    refreshed = refresh_catalogue(tmp_path)
    assert refreshed['lemmas']['B']['statement'] == '原上下文\n改写结论B'
    assert refreshed['lemmas']['B']['proof'] == '改写证明B，由 {A}。'
    assert refreshed['lemmas']['B']['uses'] == []
    assert source_path.read_bytes() == updated.encode('utf-8')
    assert 'contexts' not in json.loads(path.read_bytes())


@pytest.mark.skipif(not os.environ.get('PHAROS_BLUEPRINT_PYTHON'), reason='native parser environment not configured')
def test_migrated_fact_node_uses_real_parser_and_verbatim_source_binding(tmp_path):
    from pharos.blueprint import parse_document
    from pharos.knowledge.blueprint import relations
    tool = migration()
    fid = FactGraph(tmp_path).add(author='fixture', statement='对所有 $x$，集合 {x} 含 x_1。', proof='原证明')
    document = tool._node(tmp_path, {'fact_id': fid, 'members': []}, tmp_path)
    doc = parse_document(tmp_path, document)
    assert len(doc['nodes']) == 1
    rows, unresolved = relations(tmp_path, 'blueprint_fact', document=document)
    assert len(rows) == 1 and rows[0]['target']['fact_id'] == fid
    assert not unresolved
    source = tmp_path / doc['manifest']['entry']
    source.write_text(source.read_text(encoding='utf-8').replace('含', '不含'), encoding='utf-8')
    rows, unresolved = relations(tmp_path, 'blueprint_fact', document=document)
    assert not rows and unresolved[0]['code'] == 'unconfirmed_fact_binding'
