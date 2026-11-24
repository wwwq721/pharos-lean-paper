from pharos.core import FactGraph, GlobalMemory
from pharos.core.bm25 import tokenize


def test_chinese_keywords_match_memory_and_fact_prose(tmp_path):
    memory = GlobalMemory(tmp_path)
    mid = memory.append("plan", claim="检查紧空间的闭包性质", evidence="准备证明", author="test")
    found = memory.search("紧空间")["results_by_kind"]["plan"]["results"]
    assert found[0]["entry"]["id"] == mid
    graph = FactGraph(tmp_path)
    fid = graph.add(author="test", statement="一致分离集合的子空间离散且集合闭", proof="测试夹具")
    assert graph.search("空间")[0]["fact_id"] == fid
    assert graph.search("闭")[0]["fact_id"] == fid


def test_compatibility_normalization_keeps_mathematical_subscripts_searchable():
    assert tokenize("F₂") == tokenize("F2")
    assert tokenize("Ｆ２ compact") == ["f2", "compact"]
