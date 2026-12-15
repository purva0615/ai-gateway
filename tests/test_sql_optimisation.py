"""Protect the query reduction and quota boundary semantics without cloud I/O."""
import json
import subprocess
import sys
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from gateway.config import Model
from gateway.db import Counter, Attempt
from gateway.main import create_app
from gateway.providers import estimate_payload


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    for key in ('REDIS_URL','DATABASE_URL','MODELS_JSON'):
        monkeypatch.delenv(key, raising=False)
    token='test-sql-optimisation-admin-token-0000000'
    for key,value in {'ADMIN_TOKEN':token,'APP_ENV':'development',
                      'REPORT_SCHEDULER_ENABLED':'0','SEMANTIC_CACHE':'0',
                      'DEMO_DAILY_TOKEN_LIMIT':'50000','DEMO_DAILY_REQUEST_LIMIT':'100',
                      'DEMO_RPM':'100'}.items():
        monkeypatch.setenv(key,value)
    app=create_app('sqlite:///'+str(tmp_path/'sql.db'),registry={
        'demo-primary':Model('demo-primary','demo','demo-primary',free_confirmed=True)})
    with TestClient(app) as c:
        yield c,app.state.session,{'Authorization':'Bearer '+token}


def prepare(gateway, daily, monthly):
    c,S,admin=gateway
    a=c.post('/admin/apps',headers=admin,json={'name':'SQLTest','rpm':100,
        'daily_tokens':daily,'monthly_tokens':monthly}).json()
    k=c.post('/admin/apps/'+a['id']+'/keys',headers=admin).json()
    return a['id'],{'Authorization':'Bearer '+k['key']}


def snapshot(S):
    with S() as s:
        return {x.id:x.value for x in s.scalars(select(Counter))},list(s.scalars(select(Attempt.id)))


PAYLOAD={'model':'demo-primary','messages':[{'role':'user','content':'hello'}],'max_tokens':32}


@pytest.mark.parametrize('scope',['application_daily_tokens','application_monthly_tokens','provider_daily_tokens'])
def test_new_counter_over_cap_rolls_back(gateway,monkeypatch,scope):
    c,S,_=gateway
    daily,monthly=10000,10000
    if scope=='application_daily_tokens': daily=1
    if scope=='application_monthly_tokens': monthly=1
    if scope=='provider_daily_tokens': monkeypatch.setenv('DEMO_DAILY_TOKEN_LIMIT','1')
    _,h=prepare(gateway,daily,monthly)
    r=c.post('/v1/chat/completions',headers=h,json=PAYLOAD)
    assert r.status_code==429 and r.json()['error']['quota_scope']==scope
    counters,attempts=snapshot(S)
    assert not attempts
    assert counters and all(':rpm:' in k and not k.startswith('provider:') for k in counters)


def test_existing_counter_accepts_exact_limit_then_rejects(gateway):
    c,S,admin=gateway
    app_id,h=prepare(gateway,10000,10000)
    assert c.post('/v1/chat/completions',headers=h,json=PAYLOAD).status_code==200
    before,_=snapshot(S)
    day=next(k for k in before if k.startswith(app_id+':day:'))
    amount=before[day]
    assert c.patch('/admin/apps/'+app_id,headers=admin,json={'daily_tokens':2*amount}).status_code==200
    assert c.post('/v1/chat/completions',headers=h,json=PAYLOAD).status_code==200
    assert c.post('/v1/chat/completions',headers=h,json=PAYLOAD).status_code==429
    after,attempts=snapshot(S)
    assert after[day]==2*amount and len(attempts)==2
    assert sum(v for k,v in after.items() if k.startswith('provider:demo:req:'))==2


def test_offline_query_budget(tmp_path):
    report=tmp_path/'report.json'
    result=subprocess.run([sys.executable,'-m','scripts.cloud_performance_probe','--offline',
        '--samples','4','--output',str(report)],capture_output=True,text=True,timeout=60)
    assert result.returncode==0, result.stderr
    data=json.loads(report.read_text())
    assert data['passed'] and data['external_llm_calls']==0
    for phase in data['phases'].values():
        stats=phase['components']
        assert stats['sql_cursor_execution_ms']['samples']==13*phase['requests']
        assert stats['sql_cursor_execution_ms_event_loop']['samples']==0
        assert stats['pool']['active_at_end']==0
        assert stats['driver_commit_ms']['samples']==5*phase['requests']


def test_quota_upsert_uses_explicit_returning(gateway):
    from sqlalchemy import event
    c,S,_=gateway
    _,h=prepare(gateway,10000,10000)
    statements=[]
    def capture(conn,cursor,statement,parameters,context,executemany):
        if statement.upper().startswith('INSERT INTO COUNTERS'):
            statements.append(statement.upper())
    engine=S.kw['bind']
    event.listen(engine,'before_cursor_execute',capture)
    try:
        assert c.post('/v1/chat/completions',headers=h,json=PAYLOAD).status_code==200
    finally:
        event.remove(engine,'before_cursor_execute',capture)
    assert len(statements)==6
    assert all('RETURNING' in statement for statement in statements)


def test_concurrency_failure_summary_redacts_arbitrary_content(capsys):
    import httpx
    from scripts.verify_concurrency import check_responses
    responses=[httpx.Response(429,json={'error':{'quota_scope':'application_daily_tokens',
        'message':'private-secret'}},headers={'X-Request-ID':'a'*32}),
        httpx.Response(503,json={'error':{'message':'private-url','quota_scope':'private-scope'}},
        headers={'X-Request-ID':'private-key'})]
    with pytest.raises(AssertionError,match='expected status'):
        check_responses(responses,[200,429],'expected status')
    output=capsys.readouterr().out
    assert 'private' not in output
    assert 'application_daily_tokens' in output and 'unclassified_http_error' in output
    assert 'a'*32 in output and '503' in output
