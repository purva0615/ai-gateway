"""Offline embedding admission and cache integration tests."""
import os, uuid
from datetime import datetime, timezone, timedelta
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from gateway.config import Model
from gateway.db import Counter
from gateway.embedding_quota import reservation_plan, EmbeddingBypass
from gateway.main import create_app


@pytest.fixture
def env(monkeypatch):
    for k in ('DATABASE_URL', 'REDIS_URL', 'MODELS_JSON'):
        monkeypatch.delenv(k, raising=False)
    for k, v in {'APP_ENV':'development', 'ADMIN_TOKEN':'test-admin-token-0000000000000000000000',
                 'SEMANTIC_CACHE':'1', 'SEMANTIC_CACHE_REUSE':'1', 'EMBEDDING_FREE_CONFIRMED':'1',
                 'EMBEDDING_MODEL':'gemini-embedding-001', 'GEMINI_API_KEY':'test-only',
                 'EMBEDDING_RPM':'2', 'EMBEDDING_DAILY_REQUEST_LIMIT':'20',
                 'EMBEDDING_DAILY_TOKEN_LIMIT':'5000', 'EMBEDDING_MAX_INPUT_CHARS':'4000',
                 'DEMO_RPM':'100', 'DEMO_DAILY_REQUEST_LIMIT':'100', 'DEMO_DAILY_TOKEN_LIMIT':'50000'}.items():
        monkeypatch.setenv(k,v)


@pytest.fixture
def setup(env, tmp_path, monkeypatch):
    calls=[]
    response={'status':200,'vector':[1.0]+[0.0]*767}
    async def post(self, url, **kwargs):
        assert url == 'https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-001:embedContent'
        assert kwargs['headers']['x-goog-api-key']=='test-only'
        calls.append(kwargs['json']['content']['parts'][0]['text'])
        return httpx.Response(response['status'],json={'embedding':{'values':response['vector']}},request=httpx.Request('POST',url))
    monkeypatch.setattr(httpx.AsyncClient,'post',post)
    app=create_app('sqlite:///'+str(tmp_path/'embed.db'),registry={'demo-primary':Model('demo-primary','demo','demo-primary')})
    admin={'Authorization':'Bearer '+os.environ['ADMIN_TOKEN']}
    with TestClient(app) as c:
        def make(cache=True):
            a=c.post('/admin/apps',headers=admin,json={'name':'EmbeddingTest-'+uuid.uuid4().hex,'cache':cache,'rpm':100}).json()
            k=c.post('/admin/apps/'+a['id']+'/keys',headers=admin).json()['key']
            return {'Authorization':'Bearer '+k,'X-Cache-Public':'true','X-Cache-Semantic':'true'}
        def send(h,content,**kwargs):
            r=c.post('/v1/chat/completions',headers=h,json={'messages':[{'role':'user','content':content}],**kwargs})
            assert r.status_code==200, r.text
            return r.json()
        def counts():
            with app.state.session() as s:
                rows=list(s.scalars(select(Counter).where(Counter.id.like('embedding:gemini:%'))))
                return tuple(sum(x.value for x in rows if x.id.startswith('embedding:gemini:'+p+':')) for p in ('day','req','rpm'))
        yield make,send,counts,calls,response


def test_exact_cache_does_not_embed(setup):
    make,send,counts,calls,_=setup; h=make()
    assert not send(h,'hello')['gateway']['cache_hit']
    assert send(h,'hello')['gateway']['cache_hit']
    assert calls==['hello'] and counts()==(5,1,1)


def test_semantic_hit_counts_embedding(setup):
    make,send,counts,calls,_=setup; h=make()
    send(h,'hello')
    assert send(h,'hello ')['gateway']['semantic_similarity']==1
    assert counts()==(11,2,2)


def test_global_rpm_shared_across_apps(setup):
    make,send,counts,calls,_=setup; a=make(); b=make()
    send(a,'one'); send(b,'two')
    assert not send(b,'three')['gateway']['cache_hit']
    assert calls==['one','two'] and counts()==(6,2,2)


def test_daily_request_limit_rolls_back(setup,monkeypatch):
    monkeypatch.setenv('EMBEDDING_DAILY_REQUEST_LIMIT','1')
    make,send,counts,calls,_=setup; h=make()
    send(h,'hello'); send(h,'world')
    assert calls==['hello'] and counts()==(5,1,1)


def test_daily_byte_budget(setup,monkeypatch):
    monkeypatch.setenv('EMBEDDING_DAILY_TOKEN_LIMIT','6')
    make,send,counts,calls,_=setup; h=make()
    # Unicode byte accounting is checked directly; semantic reuse now excludes Unicode.
    assert reservation_plan('éé')[0][1] == 4
    send(h,'abcd'); send(h,'abc')
    assert calls==['abcd'] and counts()==(4,1,1)


@pytest.mark.parametrize('mode',['app_private','request_private'])
def test_ineligible_requests_do_not_embed(setup,mode):
    make,send,counts,calls,_=setup; h=make(cache=mode!='app_private')
    if mode=='request_private': h.pop('X-Cache-Public')
    send(h,'hello')
    assert calls==[] and counts()==(0,0,0)


@pytest.mark.parametrize('key,value',[('EMBEDDING_FREE_CONFIRMED','0'),('EMBEDDING_RPM','bad'),('EMBEDDING_RPM','0'),('EMBEDDING_MODEL','different'),('GEMINI_API_KEY',''),('EMBEDDING_MAX_INPUT_CHARS','2'),('SEMANTIC_CACHE','0')])
def test_disabled_or_invalid_config_bypasses(setup,monkeypatch,key,value):
    monkeypatch.setenv(key,value)
    make,send,counts,calls,_=setup; h=make()
    assert not send(h,'hello')['gateway']['cache_hit']
    assert calls==[] and counts()==(0,0,0)


@pytest.mark.parametrize('status,vector',[(429,[1.0]*768),(500,[1.0]*768),(200,[True]*768),(200,[0.0]*768),(200,[1.0])])
def test_failed_embedding_retains_reservation(setup,status,vector):
    make,send,counts,calls,response=setup; h=make()
    response.update(status=status,vector=vector)
    assert not send(h,'hello')['gateway']['cache_hit']
    assert calls==['hello'] and counts()==(5,1,1)


def test_utc_window(env):
    a=reservation_plan('x',datetime(2026,12,13,23,59,tzinfo=timezone.utc))
    b=reservation_plan('x',datetime(2026,12,14,0,0,tzinfo=timezone.utc))
    assert all(x[0]!=y[0] for x,y in zip(a,b))
