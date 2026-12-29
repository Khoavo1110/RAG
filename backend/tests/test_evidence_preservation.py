"""Offline regressions for exact, tenant-scoped retrieval evidence."""
import hashlib
from types import SimpleNamespace

import backend.app.agents.tools as tools


def document(key, content, episode=None):
    return SimpleNamespace(id=key, title=f"Document {key}", content=content,
                           metadata_json={"graphiti_episode_uuid": episode})


def hit(key, content, index=None, kind="vector"):
    return dict(document_id=key, title=f"Document {key}", content=content,
                chunk_index=index, source_type=kind)


def assert_original(source, original):
    assert source["content_hash"] == hashlib.sha256(source["content"].encode()).hexdigest()
    assert source["evidence_id"]
    assert source["char_start"] >= 0
    assert original[source["char_start"]:source["char_end"]] == source["content"]
    assert source["spans"] == [{"start": source["char_start"], "end": source["char_end"]}]


def test_fusion_keeps_two_hits_and_deduplicates_cross_retriever_copy():
    first, second = hit("a", "First paragraph", 0), hit("a", "Later answer", 1)
    merged = tools.fuse_sources([first, second], [{**second, "source_type": "text"}])
    assert [s["content"] for s in merged] == [first["content"], second["content"]]
    assert set(merged[1]["retrieval_methods"]) == {"vector", "text"}


def test_expansion_preserves_hit_near_end_of_long_document(monkeypatch):
    answer = "The unique answer is 73 seconds."
    original = "Question introduction. " * 700 + "\n\n" + answer
    monkeypatch.setattr(tools, "scoped_documents", lambda tenant: [document("a", original)])
    result = tools.expand_evidence("question", "tenant", [hit("a", answer, 19)], [])
    assert answer in "\n".join(s["content"] for s in result)
    assert result[0]["chunk_index"] == 19
    assert_original(result[0], original)
    assert result[0]["provenance"]["tenant_id"] == "tenant"


def test_max_documents_counts_documents_and_keeps_multiple_passages(monkeypatch):
    original = "Alpha answer.\n\n" + "padding " * 500 + "\n\nOmega answer."
    monkeypatch.setattr(tools, "scoped_documents", lambda tenant: [document("a", original), document("b", "Foreign budget")])
    ranked = tools.fuse_sources([hit("a", "Alpha answer.", 0), hit("a", "Omega answer.", 5), hit("b", "Foreign budget", 0)], [])
    result = tools.expand_evidence("answer", "tenant", ranked, [], max_documents=1)
    assert {s["document_id"] for s in result} == {"a"}
    assert {s["content"] for s in result} == {"Alpha answer.", "Omega answer."}
    for source in result:
        assert_original(source, original)
    assert len({s["evidence_id"] for s in result}) == 2


def test_graph_provenance_uses_original_and_excludes_foreign(monkeypatch):
    original = "Original statement."
    monkeypatch.setattr(tools, "scoped_documents", lambda tenant: [document("a", original, "allowed")])
    facts = [{"episodes": ["allowed", "foreign"], "fact": "Invented graph statement"}]
    result = tools.expand_evidence("statement", "tenant", [hit("foreign", "Secret")], facts)
    assert len(result) == 1
    assert_original(result[0], original)
    assert result[0]["provenance"]["graph_episode_ids"] == ["allowed"]
    assert "Invented" not in result[0]["content"]


def test_global_content_budget_and_exact_spans(monkeypatch):
    docs = [document(str(i), (f"Answer {i}. " * 1000)) for i in range(14)]
    monkeypatch.setattr(tools, "scoped_documents", lambda tenant: docs)
    result = tools.expand_evidence("answer", "tenant", [hit(d.id, d.content) for d in docs], [])
    assert sum(len(s["content"]) for s in result) <= 24000
    assert len({s["document_id"] for s in result}) <= 12
    for source in result:
        assert_original(source, docs[int(source["document_id"])].content)


def test_zero_document_budget_returns_empty(monkeypatch):
    monkeypatch.setattr(tools, "scoped_documents", lambda tenant: [document("a", "Answer")])
    assert tools.expand_evidence("answer", "tenant", [hit("a", "Answer")], [], max_documents=0) == []


def test_repeated_text_uses_verified_chunk_offset(monkeypatch):
    original = "x" * 800 + "same" + "x" * 796 + "same"
    monkeypatch.setattr(tools, "scoped_documents", lambda tenant: [document("a", original)])
    source = tools.expand_evidence("same", "tenant", [hit("a", "same", 2)], [])[0]
    assert_original(source, original)
    assert source["char_start"] == 1600


def test_evidence_window_never_stitches_unrelated_spans():
    original = "target first\n\n" + "noise " * 100 + "\n\ntarget second"
    chosen = tools.evidence_window(original, "target", 40)
    assert chosen in original


def test_long_hit_survives_in_exact_bounded_passages(monkeypatch):
    retrieved = "Common question text. " * 250 + "Late answer: release is blocked."
    original = "Unrelated opening.\n\n" + retrieved + "\n\nUnrelated closing."
    monkeypatch.setattr(tools, "scoped_documents", lambda tenant: [document("a", original)])
    result = tools.expand_evidence("question", "tenant", [hit("a", retrieved)], [])
    assert "".join(s["content"] for s in result) == retrieved
    assert all(len(s["content"]) <= 2400 for s in result)
    for source in result:
        assert_original(source, original)


def test_evidence_identity_is_stable_and_tenant_scoped(monkeypatch):
    original = "Context. Exact answer."
    monkeypatch.setattr(tools, "scoped_documents", lambda tenant: [document("a", original)])
    ranked = [{**hit("a", "Exact answer."), "char_start": 0}]
    first = tools.expand_evidence("answer", "one", ranked, [])[0]
    repeat = tools.expand_evidence("answer", "one", ranked, [])[0]
    other = tools.expand_evidence("answer", "two", ranked, [])[0]
    assert_original(first, original)
    assert first["char_start"] == original.index("Exact answer.")
    assert first["evidence_id"] == repeat["evidence_id"]
    assert first["evidence_id"] != other["evidence_id"]


def test_nonoriginal_hit_is_never_published(monkeypatch):
    original = "Only this original evidence is permitted."
    monkeypatch.setattr(tools, "scoped_documents", lambda tenant: [document("a", original)])
    result = tools.expand_evidence("evidence", "tenant", [hit("a", "Invented claim")], [])
    assert result[0]["content"] == original
    assert_original(result[0], original)


def test_same_text_at_different_offsets_survives_fusion_and_expansion(monkeypatch):
    text = "Same answer."
    original = text + " padding gap " + text
    second_start = original.rindex(text)
    first = {**hit("a", text), "char_start": 0, "char_end": len(text)}
    second = {**hit("a", text), "char_start": second_start,
              "char_end": second_start + len(text)}
    duplicate = {**second, "source_type": "text"}
    fused = tools.fuse_sources([first, second], [duplicate])
    assert len(fused) == 2
    assert [s["char_start"] for s in fused] == [0, second_start]
    assert set(fused[1]["retrieval_methods"]) == {"vector", "text"}
    monkeypatch.setattr(tools, "scoped_documents", lambda tenant: [document("a", original)])
    expanded = tools.expand_evidence("answer", "tenant", fused, [])
    assert [s["char_start"] for s in expanded] == [0, second_start]
    assert len({s["evidence_id"] for s in expanded}) == 2
    for source in expanded:
        assert_original(source, original)
