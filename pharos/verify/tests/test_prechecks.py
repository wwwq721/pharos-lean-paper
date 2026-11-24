"""Offline tests for pharos.verify.prechecks — the vacuousness gate."""

from __future__ import annotations

from pharos.verify import prechecks


def test_vacuous_proof_short_and_markers():
    assert prechecks.is_vacuous_proof("")[0] is True
    assert prechecks.is_vacuous_proof("QED")[0] is True
    assert prechecks.is_vacuous_proof("obvious.")[0] is True
    # markdown wrappers can't dress up an empty proof
    assert prechecks.is_vacuous_proof("```\n\n```\n> \n# \n---\n`x`")[0] is True


def test_real_one_line_proof_passes():
    proof = ("Zero is the additive identity of the integers, so adding zero to "
             "any integer n leaves the value unchanged; hence n + 0 = n.")
    assert prechecks.is_vacuous_proof(proof)[0] is False


def test_vacuous_statement():
    assert prechecks.is_vacuous_statement("x")[0] is True
    assert prechecks.is_vacuous_statement("For every integer n, n + 0 = n.")[0] is False


def test_run_prechecks_status_and_pass():
    status, detail = prechecks.run_prechecks("x", "whatever proof text this is, long enough")
    assert status == 400 and "vacuous statement" in detail
    status, detail = prechecks.run_prechecks("For every integer n, n + 0 = n.", "QED")
    assert status == 400 and "vacuous proof" in detail
    assert prechecks.run_prechecks(
        "For every integer n, n + 0 = n.",
        "Zero is the additive identity, so adding it to n changes nothing; done.",
    ) is None


def test_chinese_prose_reaches_independent_review_and_placeholder_does_not(tmp_path):
    from pharos.core import FactGraph
    from pharos.service import ResearchService
    service = ResearchService(tmp_path)
    proof_text = '两数分别写成二的整数倍，相加仍然是二的整数倍。'
    for claim in ('两个偶整数的和仍然是一个偶整数。', '偶数之和为偶数。'):
        good = service.call('fact_submit', {'statement': claim, 'proof': proof_text})
        assert not good['accepted'] and good['status'] == 'review_pending'
    for proof in ('', '证明略', '显然成立。证明略。' * 8):
        result = service.call('fact_submit', {'statement': '偶数之和为偶数。', 'proof': proof})
        assert not result['accepted'] and 'vacuous proof' in result['error']
    for empty_claim in ('', '陈述待填写。', '占位文本。' * 4):
        result = service.call('fact_submit', {'statement': empty_claim, 'proof': proof_text})
        assert not result['accepted'] and 'vacuous statement' in result['error']
    assert not FactGraph(tmp_path).list()
