import asyncio
import json
import unicodedata
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from openai import APIConnectionError, APIStatusError, APITimeoutError

from backend.app.agents import critic
from backend.app.agents.budget import BudgetExceeded, RunBudget, current_budget


@pytest.mark.parametrize('quote,content,want', [
    ('Payment is approved.', 'Payment is not approved.', False),
    ('Payment for this invoice is approved.', 'Payment for this invoice is not approved.', False),
    ('The limit is 600 seconds.', 'The limit is 60 seconds.', False),
    ('Payment is approved.', 'payment is approved.', False),
    ('The limit is 6.0.', 'The limit is 60.', False),
    ('First statement. Last statement.', 'First statement. Missing middle. Last statement.', False),
    ('Công ty\n phê duyệt.', unicodedata.normalize('NFD', 'Công ty phê duyệt.'), True),
    ('', 'Evidence', False),
])
def test_quotes_preserve_exact_semantics(quote, content, want):
    assert critic.is_quote_supported(quote, content) is want


EXPECTED = [
    {'claim_id': 'c1', 'text': 'Payment is not approved.', 'quote': 'Payment is not approved.', 'source_id': 1},
    {'claim_id': 'c2', 'text': 'The limit is 60 seconds.', 'quote': 'The limit is 60 seconds.', 'source_id': 2},
]
CONTEXT = '[1] Policy\nPayment is not approved.\n[2] Limit\nThe limit is 60 seconds.'


def verdicts():
    return [dict(claim_id=c['claim_id'], text=c['text'], quote=c['quote'], source_ids=[c['source_id']], supported=True) for c in EXPECTED]


@pytest.mark.parametrize('mutation', ['missing', 'duplicate', 'foreign', 'text', 'source', 'quote', 'empty_expected', 'duplicate_expected', 'valid'])
def test_verifier_binds_each_expected_claim(monkeypatch, mutation):
    claims = verdicts()
    expected = [dict(c) for c in EXPECTED]
    if mutation == 'missing': claims.pop()
    if mutation == 'duplicate': claims.append(dict(claims[0]))
    if mutation == 'foreign': claims[1]['claim_id'] = 'c3'
    if mutation == 'text': claims[0]['text'] = 'Payment is approved.'
    if mutation == 'source': claims[0]['source_ids'] = [1, 2]
    if mutation == 'quote': claims[0]['quote'] = 'Payment'
    if mutation == 'empty_expected': expected = []
    if mutation == 'duplicate_expected': expected[1]['claim_id'] = 'c1'
    fake = AsyncMock(return_value=json.dumps(dict(is_valid=True, complete=True, claims=claims)))
    monkeypatch.setattr(critic, 'complete', fake)
    valid, _ = asyncio.run(critic.verify_answer('question', CONTEXT, 'answer', expected_claims=expected))
    assert valid is (True if mutation == 'valid' else False)
    if mutation == 'valid':
        payload = json.loads(fake.call_args.args[0][1]['content'])
        assert payload['expected_claims'] == EXPECTED


def fake_cloud(monkeypatch, outcomes):
    calls, configs = [], []
    class Client:
        def __init__(self, **kwargs):
            configs.append(kwargs)
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def create(self, **kwargs):
            calls.append(kwargs)
            outcome = outcomes[min(len(calls)-1, len(outcomes)-1)]
            if isinstance(outcome, Exception): raise outcome
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=outcome))])
    monkeypatch.setattr(critic, 'AsyncOpenAI', Client)
    monkeypatch.setattr(critic, 'provider_config', lambda: ('https://example.test/v1', 'fake', 'model'))
    monkeypatch.setattr(critic.settings, 'LLM_PROVIDER', 'openai')
    monkeypatch.setattr(critic.asyncio, 'sleep', AsyncMock())
    return calls, configs


def status_error(status):
    return APIStatusError(f'{status} private-secret', response=httpx.Response(status, request=httpx.Request('POST', 'https://example.test')), body=None)


@pytest.mark.parametrize('status', [400, 401, 403, 429])
def test_cloud_permanent_failure_never_retries(monkeypatch, status):
    calls, _ = fake_cloud(monkeypatch, [status_error(status)])
    with pytest.raises(APIStatusError): asyncio.run(critic.complete([]))
    assert len(calls) == 1


@pytest.mark.parametrize('failure', [status_error(502), status_error(503), status_error(504), APIConnectionError(request=httpx.Request('POST', 'https://example.test'))])
def test_cloud_transient_attempts_are_bounded_and_counted(monkeypatch, failure):
    calls, configs = fake_cloud(monkeypatch, [failure, 'ok'])
    budget = RunBudget(max_model_calls=2, timeout=3)
    token = current_budget.set(budget)
    try: assert asyncio.run(critic.complete([], timeout=60)) == 'ok'
    finally: current_budget.reset(token)
    assert budget.model_calls == len(calls) == 2
    assert all(0 < c['timeout'] <= 3 for c in configs)


def test_budget_blocks_second_attempt(monkeypatch):
    calls, _ = fake_cloud(monkeypatch, [status_error(503), 'ok'])
    budget = RunBudget(max_model_calls=1)
    token = current_budget.set(budget)
    try:
        with pytest.raises(BudgetExceeded): asyncio.run(critic.complete([]))
    finally: current_budget.reset(token)
    assert len(calls) == budget.model_calls == 1


def test_no_budget_still_has_two_attempt_ceiling(monkeypatch):
    calls, _ = fake_cloud(monkeypatch, [status_error(503)])
    with pytest.raises(APIStatusError): asyncio.run(critic.complete([]))
    assert len(calls) == 2


def test_expired_budget_prevents_network(monkeypatch):
    calls, _ = fake_cloud(monkeypatch, ['ok'])
    token = current_budget.set(RunBudget(timeout=0))
    try:
        with pytest.raises(BudgetExceeded): asyncio.run(critic.complete([]))
    finally: current_budget.reset(token)
    assert not calls


def test_read_timeout_is_not_retried(monkeypatch):
    error = APITimeoutError(request=httpx.Request('POST', 'https://example.test'))
    error.__cause__ = httpx.ReadTimeout('read timeout')
    calls, _ = fake_cloud(monkeypatch, [error, 'ok'])
    with pytest.raises(APITimeoutError): asyncio.run(critic.complete([]))
    assert len(calls) == 1


def test_backoff_cannot_exceed_remaining_budget(monkeypatch):
    calls, _ = fake_cloud(monkeypatch, [status_error(503), 'ok'])
    budget = RunBudget(timeout=0.1)
    token = current_budget.set(budget)
    try:
        with pytest.raises(BudgetExceeded): asyncio.run(critic.complete([]))
    finally: current_budget.reset(token)
    assert len(calls) == budget.model_calls == 1


def test_inflight_provider_is_cancelled_by_deadline(monkeypatch):
    original_sleep = asyncio.sleep
    class Client:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def create(self, **kwargs): await original_sleep(1)
    monkeypatch.setattr(critic, 'AsyncOpenAI', Client)
    monkeypatch.setattr(critic, 'provider_config', lambda: ('https://example.test/v1', 'fake', 'model'))
    monkeypatch.setattr(critic.settings, 'LLM_PROVIDER', 'openai')
    budget = RunBudget(timeout=0.02)
    token = current_budget.set(budget)
    try:
        with pytest.raises(TimeoutError): asyncio.run(critic.complete([]))
    finally: current_budget.reset(token)
    assert budget.model_calls == 1


@pytest.mark.parametrize('provider', ['openai', 'ollama'])
def test_client_setup_and_request_share_one_deadline(monkeypatch, provider):
    calls = []
    class Client:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
        async def __aenter__(self):
            await asyncio.sleep(0.06)
            return self
        async def __aexit__(self, *args): pass
        async def create(self, **kwargs):
            calls.append(kwargs)
            await asyncio.sleep(0.06)
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='ok'))])
        async def post(self, url, **kwargs):
            calls.append(kwargs)
            await asyncio.sleep(0.06)
            return httpx.Response(200, json={'message': {'content': 'ok'}}, request=httpx.Request('POST', url))
    monkeypatch.setattr(critic, 'AsyncOpenAI', Client)
    monkeypatch.setattr(httpx, 'AsyncClient', Client)
    monkeypatch.setattr(critic, 'provider_config', lambda: ('https://example.test/v1', 'fake', 'model'))
    monkeypatch.setattr(critic.settings, 'LLM_PROVIDER', provider)
    budget = RunBudget(timeout=0.08)
    token = current_budget.set(budget)
    try:
        with pytest.raises(TimeoutError): asyncio.run(critic.complete([]))
    finally: current_budget.reset(token)
    assert len(calls) == budget.model_calls == 1
    assert 0 < calls[0]['timeout'] < 0.04


@pytest.mark.parametrize('provider', ['openai', 'ollama'])
def test_client_setup_is_cancelled_before_any_request(monkeypatch, provider):
    calls = []
    class Client:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
        async def __aenter__(self):
            await asyncio.sleep(0.08)
            return self
        async def __aexit__(self, *args): pass
        async def create(self, **kwargs): calls.append(kwargs)
        async def post(self, *args, **kwargs): calls.append(kwargs)
    monkeypatch.setattr(critic, 'AsyncOpenAI', Client)
    monkeypatch.setattr(httpx, 'AsyncClient', Client)
    monkeypatch.setattr(critic, 'provider_config', lambda: ('https://example.test/v1', 'fake', 'model'))
    monkeypatch.setattr(critic.settings, 'LLM_PROVIDER', provider)
    budget = RunBudget(timeout=0.02)
    token = current_budget.set(budget)
    try:
        with pytest.raises(TimeoutError): asyncio.run(critic.complete([]))
    finally: current_budget.reset(token)
    assert not calls
    assert budget.model_calls == 0


def test_concurrent_budget_isolation(monkeypatch):
    fake_cloud(monkeypatch, ['ok'])
    async def one(limit):
        budget = RunBudget(max_model_calls=limit)
        token = current_budget.set(budget)
        try:
            await asyncio.sleep(0)
            await critic.complete([])
            return budget.model_calls
        finally: current_budget.reset(token)
    async def run(): return await asyncio.gather(one(1), one(2))
    assert asyncio.run(run()) == [1, 1]
    assert current_budget.get() is None


@pytest.mark.parametrize('status,want_calls', [(429, 1), (401, 1), (503, 2)])
def test_ollama_attempt_policy_and_deadline(monkeypatch, status, want_calls):
    original = httpx.AsyncClient
    calls, timeouts = [], []
    def handler(request):
        calls.append(request)
        return httpx.Response(status, json={'error': 'private-secret'})
    def client(**kwargs):
        timeouts.append(kwargs['timeout'])
        return original(transport=httpx.MockTransport(handler), **kwargs)
    monkeypatch.setattr(httpx, 'AsyncClient', client)
    monkeypatch.setattr(critic, 'provider_config', lambda: ('http://localhost:11434/v1', 'ollama', 'local'))
    monkeypatch.setattr(critic.settings, 'LLM_PROVIDER', 'ollama')
    monkeypatch.setattr(critic.asyncio, 'sleep', AsyncMock())
    budget = RunBudget(timeout=3)
    token = current_budget.set(budget)
    try:
        with pytest.raises(httpx.HTTPStatusError): asyncio.run(critic.complete([]))
    finally: current_budget.reset(token)
    assert len(calls) == budget.model_calls == want_calls
    assert all(0 < t <= 3 for t in timeouts)
