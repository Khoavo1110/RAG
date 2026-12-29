import asyncio
from unittest.mock import AsyncMock


def test_public_agent_path_runs_controller_and_strict_generation(monkeypatch):
    import backend.app.agents.router as router
    from backend.app.agents.controller import AgentController
    captured = []
    async def run(self,state,**adapters):
        captured.append(state)
        return await adapters['generate'](state,[{'title':'Policy','document_id':'p','content':'Mai approves payment.'}])
    monkeypatch.setattr(AgentController,'run',run)
    monkeypatch.setattr(router,'complete',AsyncMock(return_value='{"claims":[{"source_id":1,"quote":"Mai approves payment.","text":"Mai approves payment."}]}'))
    verifier=AsyncMock(return_value=(True,''))
    monkeypatch.setattr(router,'verify_answer',verifier)
    result=asyncio.run(router.AgenticRAG().ainvoke({'query':'Who approves?','agentic':True,'route':'documents'}))
    assert captured and result['answer_mode']=='verified'
    assert verifier.call_args.kwargs['expected_claims'][0]['claim_id']=='c1'


def test_message_envelope_keeps_legacy_steps_readable():
    from types import SimpleNamespace
    from backend.app.main import message_json
    legacy=SimpleNamespace(id='1',role='assistant',text='Answer',sources=[],steps=['Retrieved'])
    assert message_json(legacy)['steps']==['Retrieved']
    legacy.steps={'version':1,'items':['Retrieved'],'agent_run':{'version':1,'outcome':'extractive'}}
    result=message_json(legacy)
    assert result['agent_run']['outcome']=='extractive'
    assert result['steps']==['Retrieved']


def test_query_api_defaults_to_agentic():
    from backend.app.schemas import QueryRequest
    assert QueryRequest(query='Question').agentic is True


def test_agent_retrieval_obeys_selected_tools(monkeypatch):
    import backend.app.agents.router as router
    lexical_calls=[]
    monkeypatch.setattr(router,'lexical_search',lambda q,t:lexical_calls.append((q,t)) or [])
    vector=AsyncMock()
    monkeypatch.setattr(router,'graph_search',vector)
    async def run():
        return await router.AgenticRAG()._search('Question',['lexical'],'tenant',asyncio.Semaphore(2))
    result=asyncio.run(run())
    assert lexical_calls==[('Question','tenant')]
    vector.assert_not_called()
    assert result['errors']==[]


def test_grounded_generation_cannot_omit_a_supported_task():
    from backend.app.agents.router import validate_task_claims
    tasks=[{'id':'q1'},{'id':'q2'}]
    coverage=[{'task_id':'q1','status':'supported','evidence_ids':['e1']},
              {'task_id':'q2','status':'supported','evidence_ids':['e2']}]
    sources=[{'evidence_id':'e1'},{'evidence_id':'e2'}]
    payload={'claims':[{'task_id':'q1','source_id':1,'quote':'Source','text':'Answer'}]}
    assert validate_task_claims(payload,tasks,coverage,sources) is False
