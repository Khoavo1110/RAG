"""Regression tests for domain-agnostic retrieval, planner fallback, and grounding."""
import asyncio
import datetime
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import backend.app.agents.critic as critic
import backend.app.agents.router as router
import backend.app.agents.tools as tools
from backend.app.agents.controller import AgentController


def test_no_hardcoded_demo_entities_or_year_in_tools():
    assert not hasattr(tools, 'SPECIAL_ENTITIES')
    assert tools.extract_document_date('Báo cáo ngày 18/09', '') is None
    assert tools.extract_document_date('Báo cáo ngày 18/09/2025', '') == datetime.date(2025, 9, 18)
    assert 'hóa đơn đợt hai' not in tools.AMENDMENT_INDICATORS


def test_relative_recency_boost_uses_candidate_pool_dates():
    older = {
        'document_id': 'old', 'title': 'Hợp đồng gốc',
        'content': 'Ban hành ngày 01/03/2025.', 'chunk_index': 0, 'source_type': 'vector'
    }
    newer = {
        'document_id': 'new', 'title': 'Thông báo mới',
        'content': 'Ban hành ngày 15/10/2025.', 'chunk_index': 0, 'source_type': 'vector'
    }
    fused = tools.fuse_sources([older, newer], [])
    by_id = {s['document_id']: s['fusion_score'] for s in fused}
    # Newer document relative to pool median gets moderate 1.15x boost, even outside 2026.
    assert by_id['new'] > by_id['old']


def test_generic_missing_acronyms_do_not_drop_valid_hits(monkeypatch):
    doc = SimpleNamespace(
        id='d1', title='DOC-A-01', content='Chính sách triển khai dự án Zenith.',
        metadata_json={}
    )
    monkeypatch.setattr(tools, 'scoped_documents', lambda tenant: [doc])
    hits = [{'document_id': 'd1', 'title': doc.title, 'content': doc.content, 'source_type': 'text'}]
    result = tools.expand_evidence('So sánh SLA và KPI của dự án Zenith', 'tenant', hits, [])
    assert len(result) == 1
    assert result[0]['document_id'] == 'd1'


def test_lexical_search_prefers_exact_vietnamese_diacritics(monkeypatch):
    docs = [
        SimpleNamespace(id='a', title='Doc A', content='Thong tin ma don hang mau.'),
        SimpleNamespace(id='b', title='Doc B', content='Thông tin mã đơn hàng mẫu.'),
    ]
    class FakeQuery:
        def all(self): return docs
    class FakeDB:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def query(self, *a): return FakeQuery()
    monkeypatch.setattr(tools, 'SessionLocal', lambda: FakeDB())
    monkeypatch.setattr(tools, 'tenant_filter', lambda q, t: q)
    ranked = tools.lexical_search('mã đơn hàng', 'tenant')
    assert ranked[0]['document_id'] == 'b'


def test_plan_invalid_gracefully_generates_from_retrieved_sources():
    async def bad_planner(messages, **kwargs):
        return 'not-json'
    async def search(query, tools_list):
        return {'sources': [{'document_id': 'p1', 'title': 'Policy', 'content': 'Approval required.'}], 'errors': []}
    generate = AsyncMock(return_value={
        'final_answer': 'Approval required. [1]', 'sources': [],
        'thought_process': [], 'answer_mode': 'verified'
    })
    result = asyncio.run(AgentController().run(
        {'query': 'Is approval required?', 'route': 'documents'},
        search=search, generate=generate, llm=bad_planner
    ))
    assert generate.await_count == 1
    assert result['answer_mode'] == 'verified'
    assert result['agent_run']['stop_reason'] == 'plan_invalid'


def test_controller_preserves_original_source_evidence_hash():
    async def llm(messages, **kwargs):
        prompt = messages[0]['content']
        if 'Lập kế hoạch' in prompt:
            return json.dumps({'tasks': [{'id': 'q1', 'question': 'Who?', 'tools': ['lexical'], 'depends_on': []}]})
        return json.dumps({'items': [{'task_id': 'q1', 'status': 'supported', 'evidence_ids': ['e1'], 'next_query': None, 'tools': ['lexical']}]})
    async def search(query, tools_list):
        return {'sources': [{'document_id': 'd1', 'title': 'Doc', 'content': 'Mai.', 'evidence_id': 'sha256-orig'}], 'errors': []}
    generate = AsyncMock(return_value={'final_answer': 'Mai. [1]', 'sources': [], 'thought_process': [], 'answer_mode': 'verified'})
    result = asyncio.run(AgentController().run({'query': 'Who?', 'route': 'documents'}, search=search, generate=generate, llm=llm))
    assert result['sources'][0]['evidence_id'] == 'e1'
    assert result['sources'][0]['source_evidence_id'] == 'sha256-orig'


def test_prepare_structured_answer_keeps_missing_information():
    raw = json.dumps({
        'claims': [{'source_id': 1, 'quote': 'A is 10.', 'text': 'A is 10.'}],
        'missing_information': ['Tài liệu không nêu giá trị B.']
    })
    out = json.loads(router.prepare_structured_answer(raw, {}, [{'evidence_id': 'e1', 'content': 'A is 10.'}]))
    assert out['missing_information'] == ['Tài liệu không nêu giá trị B.']


def test_verifier_normalizes_nfc_and_whitespace_for_expected_claim_text(monkeypatch):
    import unicodedata
    expected = [{'claim_id': 'c1', 'text': 'Công ty phê duyệt.', 'quote': 'Công ty phê duyệt.', 'source_id': 1}]
    verdict = {
        'is_valid': True, 'complete': True,
        'claims': [{
            'claim_id': 'c1',
            'text': unicodedata.normalize('NFD', 'Công ty   phê duyệt. '),
            'quote': 'Công ty phê duyệt.',
            'source_ids': [1],
            'supported': True
        }]
    }
    monkeypatch.setattr(critic, 'complete', AsyncMock(return_value=json.dumps(verdict, ensure_ascii=False)))
    valid, _ = asyncio.run(critic.verify_answer('Ai duyệt?', '[1] Doc\nCông ty phê duyệt.', 'Công ty phê duyệt. [1]', expected_claims=expected))
    assert valid is True


def test_preserves_constraints_allows_appositive_responsibility_but_blocks_role_drift():
    quote = 'Lê Quang, EMP-003, Giám đốc công nghệ, chịu trách nhiệm kiến trúc ATLAS-26'
    assert router.preserves_constraints('Lê Quang phụ trách kiến trúc.', quote) is True
    # Must still reject distinct action verbs like "đề nghị" vs "phê duyệt".
    assert router.preserves_constraints('Mai Lan đề nghị chi tiền.', 'Mai Lan phê duyệt chi tiền.') is False
    # Must still reject crossing a semicolon to another person's responsibility.
    assert router.preserves_constraints('Trần Mai phê duyệt chi tiền.', 'Trần Mai xác nhận; Nguyễn Linh phê duyệt chi tiền.') is False


def test_chunk_embeddings_are_batched_for_large_documents(monkeypatch):
    from backend.app.ingestion.chunker import DocumentChunker
    import langchain_google_genai
    batch_sizes = []
    class FakeEmbeddings:
        def __init__(self, **kwargs): pass
        def embed_documents(self, texts):
            batch_sizes.append(len(texts))
            return [[0.1] * 3072 for _ in texts]
    monkeypatch.setattr(langchain_google_genai, 'GoogleGenerativeAIEmbeddings', FakeEmbeddings)
    monkeypatch.setattr('backend.app.ingestion.chunker.settings.GEMINI_API_KEY', 'fake-key')
    vectors = DocumentChunker().generate_embeddings([f'chunk {i}' for i in range(70)], batch_size=32)
    assert len(vectors) == 70
    assert batch_sizes == [32, 32, 6]


def test_agent_skips_graph_when_workspace_has_no_episodes(monkeypatch):
    captured = {}
    async def fake_run(self, state, **adapters):
        captured['route'] = state['route']
        return {'final_answer': 'ok', 'sources': [], 'thought_process': [], 'answer_mode': 'no_evidence'}
    monkeypatch.setattr(AgentController, 'run', fake_run)
    monkeypatch.setattr(router, 'has_graph_data', lambda tenant: False)
    asyncio.run(router.AgenticRAG().ainvoke({'query': 'Question', 'tenant_id': 'fresh', 'route': 'hybrid', 'agentic': True}))
    assert captured['route'] == 'documents'


def test_access_key_guard_protects_api_but_keeps_health_open(monkeypatch):
    from fastapi.testclient import TestClient
    import backend.app.main as main_mod
    monkeypatch.setattr(main_mod.settings, 'APP_ACCESS_KEY', 'super-secret-demo-key')
    monkeypatch.setattr(main_mod, 'init_db', lambda: None)
    monkeypatch.setattr(main_mod, 'recover_stuck_documents', lambda: None)
    client = TestClient(main_mod.app)
    assert client.get('/api/health').status_code == 200
    assert client.get('/api/workspaces').status_code == 401
    assert client.get('/api/workspaces', headers={'X-Access-Key': 'wrong'}).status_code == 401
    monkeypatch.setattr(main_mod, 'get_db', lambda: None)
    resp = client.get('/api/models', headers={'X-Access-Key': 'super-secret-demo-key'})
    assert resp.status_code != 401


def test_repair_prompt_keeps_agent_task_mapping_and_surfaces_mapping_error(monkeypatch):
    seen_prompts = []
    replies = [
        # Attempt 0: missing task_id -> triggers task_claim_mapping
        json.dumps({'claims': [{'source_id': 1, 'quote': 'Atlas go-live 21/10.', 'text': 'Atlas vận hành 21/10.'}], 'missing_information': []}, ensure_ascii=False),
        # Attempt 1 (repair): correct task_id and source_id
        json.dumps({'claims': [
            {'task_id': 'q1', 'source_id': 1, 'quote': 'Atlas go-live 21/10.', 'text': 'Atlas vận hành 21/10.'},
            {'task_id': 'q2', 'source_id': 2, 'quote': 'CR-07 replaced 15/10.', 'text': 'CR-07 thay thế mốc 15/10.'},
        ], 'missing_information': []}, ensure_ascii=False),
    ]
    async def fake_complete(messages, **kwargs):
        seen_prompts.append(messages[1]['content'])
        return replies.pop(0)
    monkeypatch.setattr(router, 'complete', fake_complete)
    monkeypatch.setattr(router, 'verify_answer', AsyncMock(return_value=(True, '')))
    state = {
        'query': 'Atlas vận hành khi nào và vì sao?',
        'tenant_id': 't',
        'route': 'documents',
        '_strict_claims': True,
        '_prepared_sources': [
            {'document_id': 'd1', 'title': 'CR-07', 'content': 'Atlas go-live 21/10.', 'evidence_id': 'e1'},
            {'document_id': 'd2', 'title': 'STEER-09', 'content': 'CR-07 replaced 15/10.', 'evidence_id': 'e2'},
        ],
        '_agent_tasks': [
            {'id': 'q1', 'question': 'Khi nào?', 'tools': ['lexical'], 'depends_on': []},
            {'id': 'q2', 'question': 'Vì sao?', 'tools': ['vector'], 'depends_on': []},
        ],
        '_agent_coverage': [
            {'task_id': 'q1', 'status': 'supported', 'evidence_ids': ['e1'], 'next_query': None, 'tools': ['lexical']},
            {'task_id': 'q2', 'status': 'supported', 'evidence_ids': ['e2'], 'next_query': None, 'tools': ['vector']},
        ],
    }
    res = asyncio.run(router.AgenticRAG()._ainvoke(state))
    assert res['answer_mode'] == 'verified'
    assert len(seen_prompts) == 2
    assert 'KẾ HOẠCH VÀ ĐỘ PHỦ' in seen_prompts[1]
    assert 'ÁNH XẠ [n] -> evidence_id' in seen_prompts[1]
    assert 'task_id/source_id' in seen_prompts[1]


def test_controller_reports_quota_reason_instead_of_verification_message():
    class FakeQuotaError(Exception):
        status_code = 429
    async def quota_llm(messages, **kwargs):
        raise FakeQuotaError('rate limited')
    async def search(query, tools_list):
        return {'sources': [{'document_id': 'p1', 'title': 'Policy', 'content': 'Evidence.'}], 'errors': []}
    generate = AsyncMock()
    result = asyncio.run(AgentController().run(
        {'query': 'Question?', 'route': 'documents'},
        search=search, generate=generate, llm=quota_llm
    ))
    assert result['agent_run']['stop_reason'] == 'provider_access_or_quota'
    assert result['answer_mode'] == 'extractive'
    assert 'quota' in result['failure_reason'].lower() or '429' in result['failure_reason']
    assert 'Bản tổng hợp chưa được xác nhận' not in result['failure_reason']


def test_render_grounded_answer_dedupes_citations_and_labels_missing():
    sources = [{'document_id': 'd1', 'title': 'Doc', 'content': 'Ngân sách Atlas là 2.580 triệu.'}]
    raw = json.dumps({
        'claims': [{'source_id': 1, 'quote': 'Ngân sách Atlas là 2.580 triệu.', 'text': 'Ngân sách Atlas là 2.580 triệu [1].'}],
        'missing_information': ['Lương Lê Quang', 'Tài liệu không nêu lợi nhuận công ty.'],
    }, ensure_ascii=False)
    rendered, err = router._render_grounded_answer_detail(raw, sources)
    assert err is None
    assert '[1]. [1]' not in rendered
    assert 'Ngân sách Atlas là 2.580 triệu. [1]' in rendered
    assert 'Chưa có thông tin trong tài liệu: Lương Lê Quang' in rendered
    assert 'Tài liệu không nêu lợi nhuận công ty.' in rendered
    assert 'Chưa có thông tin trong tài liệu: Tài liệu không nêu lợi nhuận công ty.' not in rendered


def test_agent_context_exposes_direct_allowed_source_ids(monkeypatch):
    seen = []
    async def fake_complete(messages, **kwargs):
        seen.append(messages[1]['content'])
        return json.dumps({'claims': [
            {'task_id': 'q1', 'source_id': 1, 'quote': 'A=1.', 'text': 'A=1.'},
            {'task_id': 'q2', 'source_id': 2, 'quote': 'B=2.', 'text': 'B=2.'},
        ], 'missing_information': []})
    monkeypatch.setattr(router, 'complete', fake_complete)
    monkeypatch.setattr(router, 'verify_answer', AsyncMock(return_value=(True, '')))
    state = {
        'query': 'A and B?', 'tenant_id': 't', 'route': 'documents', '_strict_claims': True,
        '_prepared_sources': [
            {'document_id': 'd1', 'title': 'D1', 'content': 'A=1.', 'evidence_id': 'e1'},
            {'document_id': 'd2', 'title': 'D2', 'content': 'B=2.', 'evidence_id': 'e2'},
        ],
        '_agent_tasks': [
            {'id': 'q1', 'question': 'A?', 'tools': ['lexical'], 'depends_on': []},
            {'id': 'q2', 'question': 'B?', 'tools': ['vector'], 'depends_on': []},
        ],
        '_agent_coverage': [
            {'task_id': 'q1', 'status': 'supported', 'evidence_ids': ['e1'], 'next_query': None, 'tools': ['lexical']},
            {'task_id': 'q2', 'status': 'supported', 'evidence_ids': ['e2'], 'next_query': None, 'tools': ['vector']},
        ],
    }
    res = asyncio.run(router.AgenticRAG()._ainvoke(state))
    assert res['answer_mode'] == 'verified'
    assert '"allowed_source_ids": [1]' in seen[0]
    assert '"allowed_source_ids": [2]' in seen[0]


def test_boundary_aware_chunker_preserves_verbatim_substrings():
    from backend.app.ingestion.chunker import DocumentChunker
    text = (
        '# Phần 1\n' + ('Nội dung điều khoản hợp đồng dài. ' * 20) +
        '\n\n# Phần 2\n' + ('Thông tin thanh toán chi tiết theo đợt. ' * 20)
    )
    chunks = DocumentChunker(chunk_size=400, chunk_overlap=50).split_text(text)
    assert len(chunks) >= 3
    for chunk in chunks:
        assert len(chunk) <= 400
        assert chunk in text
    assert any(c.startswith('# Phần 2') for c in chunks) or any('# Phần 2' in c for c in chunks)
    # Check start and end of original text are covered.
    assert text[:50] in chunks[0]
    assert text[-50:] in chunks[-1]


def test_vector_search_casts_halfvec_on_postgresql(monkeypatch):
    from pgvector.sqlalchemy import HALFVEC
    import backend.app.agents.tools as tools_mod
    from sqlalchemy.dialects import postgresql
    from sqlalchemy import cast
    from backend.app.schemas import DocumentChunk
    expr = cast(DocumentChunk.embedding, HALFVEC(3072)).cosine_distance([0.0] * 3072)
    compiled = str(expr.compile(dialect=postgresql.dialect()))
    assert 'halfvec(3072)' in compiled.lower()
    assert '<=>' in compiled
