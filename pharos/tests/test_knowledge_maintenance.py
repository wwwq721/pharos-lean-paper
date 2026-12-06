import json
import os

import pytest

from pharos import knowledge_maintenance as maintenance


def _write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(content), encoding='utf-8')
    return path


def test_inventory_reports_shared_material_without_writing(tmp_path):
    root = tmp_path / 'research'
    receipts = root / maintenance.RECEIPTS
    build = {'inventories': {'instance': {'files': ['same.lean']}}}
    good = _write(receipts / 'success-01.json', {'status': 'verified', 'owned_build': build})
    bad = _write(receipts / 'failure-01.json', {'status': 'error', 'owned_build': build})
    found = maintenance.inventory(root, (good.name, bad.name))
    assert [row['status'] for row in found['receipts']] == ['error', 'verified']
    assert found['repeated_inventories'][0]['receipts'] == [good.name, bad.name]
    assert len(list(receipts.iterdir())) == 2


def test_preview_protects_compilation_and_external_acceptance(tmp_path):
    root = tmp_path / 'research'
    receipts = root / maintenance.RECEIPTS
    proof = _write(receipts / 'success-01.json', {'status': 'verified'})
    previous = _write(receipts / 'compiled-01.json', {
        'status': 'error', 'owned_build': {'modules': [{'returncode': 0}]}})
    failed = _write(receipts / 'failed-01.json', {'status': 'error', 'error': 'unknown identifier'})
    archive = tmp_path / 'acceptance'
    _write(archive / 'release.json', {'receipt': failed.stem})
    assert maintenance.preview(root, proof.name)['reasons'] == ['proof_or_nonfailure']
    assert maintenance.preview(root, previous.name)['reasons'] == ['recorded_compilation']
    assert maintenance.preview(root, failed.name, [archive])['reasons'] == ['referenced']


@pytest.mark.skipif(os.name != 'nt', reason='The reviewed staging command uses NTFS')
def test_stage_checks_plan_and_preserves_diagnostic(tmp_path):
    root = tmp_path / 'research'
    candidate = _write(root / maintenance.RECEIPTS / 'failed-01.json', {
        'status': 'error', 'theorem': 'Demo.check', 'error': 'unknown identifier',
        'timings': {'interrupted_stage': {'name': 'compile'}}})
    staging = tmp_path / 'pending'
    staging.mkdir()
    plan = maintenance.preview(root, candidate.name)
    assert plan['eligible']
    with pytest.raises(ValueError, match='approved eligible preview'):
        maintenance.stage(root, candidate.name, (), '0' * 64, staging)
    assert candidate.is_file()
    result = maintenance.stage(root, candidate.name, (), plan['plan_sha256'], staging)
    assert not candidate.exists()
    assert result['state'] == 'staged'
    verified = maintenance.verify_stage(root, plan['sha256'])
    assert verified['verified']
    assert verified['diagnostic']['error'] == 'unknown identifier'


@pytest.mark.skipif(os.name != 'nt', reason='Uses transparent NTFS compression')
def test_compact_preserves_exact_receipt(tmp_path):
    root = tmp_path / 'research'
    source = _write(root / maintenance.RECEIPTS / 'verified-01.json', {
        'status': 'verified', 'details': 'same proof bytes' * 10000})
    digest = maintenance._digest(source)
    observation = maintenance.compact(root, source.name, digest)
    assert maintenance._digest(source) == digest
    assert observation['saved_bytes'] > 0
    assert maintenance.compact(root, source.name, digest)['saved_bytes'] == 0
