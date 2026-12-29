import asyncio
import json
from unittest.mock import AsyncMock

from backend.app.agents.budget import RunBudget, current_budget


def run_controller(replies, search, **state):
    from backend.app.agents.controller import AgentController
    calls = []
    async def llm(messages, **kwargs):
        current_budget.get().consume_model_call()
        return json.dumps(replies.pop(0))
    async def retrieve(query, tools):
        calls.append((query, tools))
        return await search(query, tools)
    generate = AsyncMock(return_value={'final_answer':'Answer [1]', 'sources':[],
                                     'thought_process':[], 'answer_mode':'verified'})
    result = asyncio.run(AgentController().run(
        {'query':'Who approves payment?', 'route':'documents', **state},
        search=retrieve, generate=generate, llm=llm))
    return result, calls, generate


def plan(tools=None):
    return {'tasks':[{'id':'q1','question':'Who approves payment?',
                      'tools':tools or ['lexical'], 'depends_on':[]}]}


def assessment(status, ids=None, query=None):
    return {'items':[{'task_id':'q1','status':status,'evidence_ids':ids or [],
                      'next_query':query,'tools':['lexical']}]}


def test_agent_chooses_tool_then_stops_when_supported():
    async def search(*args):
        return {'sources':[{'document_id':'policy','title':'Policy','content':'Mai approves payment.'}], 'errors':[]}
    result,calls,generate = run_controller([plan(),assessment('supported',['e1'])],search)
    assert calls == [('Who approves payment?',['lexical'])]
    assert result['agent_run']['stop_reason'] == 'coverage_satisfied'
    assert result['agent_run']['rounds'] == 1
    assert result['agent_run']['model_calls'] == 2
    assert generate.await_count == 1


def test_agent_retrieves_again_only_for_missing_evidence():
    async def search(query, tools):
        return {'sources':[] if 'Who' in query else [{'document_id':'p','title':'Policy','content':'Mai approves payment.'}], 'errors':[]}
    result,calls,_ = run_controller([plan(),assessment('missing',query='payment approval policy'),
                                     assessment('supported',['e1'])],search)
    assert [q for q,_ in calls] == ['Who approves payment?','payment approval policy']
    assert result['agent_run']['rounds'] == 2
    assert result['agent_run']['coverage'][0]['status'] == 'supported'


def test_agent_stops_repeated_query_without_extra_model_calls():
    async def search(*args): return {'sources':[], 'errors':[]}
    result,calls,generate = run_controller([plan(),assessment('missing',query='Who approves payment?')],search)
    assert len(calls)==1
    assert result['answer_mode']=='no_evidence'
    assert result['agent_run']['stop_reason']=='repeated_query'
    generate.assert_not_called()


def test_agent_does_not_allow_planner_to_enable_graph_in_documents_mode():
    async def search(query,tools):
        assert 'graph' not in tools and 'web' not in tools
        return {'sources':[], 'errors':[]}
    result,_,_=run_controller([plan(['graph'])],search)
    assert result['agent_run']['events'][0]['status']=='invalid'
    assert result['answer_mode']=='no_evidence'


def test_agent_rejects_coverage_which_omits_a_task():
    async def search(*args):
        return {'sources':[{'document_id':'p','title':'P','content':'Source.'}], 'errors':[]}
    replies=[{'tasks':[{'id':'q1','question':'First','tools':['lexical']},
                       {'id':'q2','question':'Second','tools':['vector']}]},
             assessment('supported',['e1'])]
    result,_,generate=run_controller(replies,search)
    assert result['agent_run']['stop_reason']=='assessment_invalid'
    assert result['answer_mode']=='extractive'
    generate.assert_not_called()


def test_agent_keeps_tool_failure_distinct_from_empty_corpus():
    async def search(*args): return {'sources':[], 'errors':['vector_unavailable']}
    result,_,_=run_controller([plan(),assessment('missing')],search)
    assert result['answer_mode']=='unavailable'
    assert 'chưa tìm thấy' not in result['final_answer'].lower()


def test_agent_preserves_partial_status_after_budget_runs_out():
    async def search(*args):
        return {'sources':[{'document_id':'p','title':'P','content':'Evidence.'}], 'errors':[]}
    result,_,_=run_controller([plan(),assessment('partial',['e1'])],search)
    assert result['agent_run']['coverage_status']=='partial'
    assert result['agent_run']['missing_task_ids']==['q1']
    assert 'Chưa đủ' in result['final_answer']


def test_agent_resets_budget_context_after_exception():
    async def search(*args): raise RuntimeError('test')
    result,_,_=run_controller([plan(),assessment('missing')],search)
    assert current_budget.get() is None
    assert result['answer_mode']=='unavailable'


def test_same_text_at_new_span_is_new_evidence():
    calls=[0]
    async def search(*args):
        calls[0]+=1
        start=0 if calls[0]==1 else 25
        return {'sources':[{'document_id':'p','title':'P','content':'Same answer.',
                             'char_start':start,'char_end':start+12}], 'errors':[]}
    result,_,_=run_controller([plan(),assessment('partial',['e1'],query='approval policy'),
                              assessment('supported',['e2'])],search)
    assert len(result['sources'])==2
    assert result['agent_run']['stop_reason']=='coverage_satisfied'
