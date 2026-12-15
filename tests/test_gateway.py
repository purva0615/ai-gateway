import os
os.environ.setdefault('ADMIN_TOKEN','test-admin-token-0000000000000000000000')
os.environ.setdefault('DATA_DIR','/tmp/ai-gateway-tests')
import pytest
from fastapi.testclient import TestClient
from gateway.main import create_app
from gateway.config import Model
from gateway.providers import Compatible
import httpx
A={'Authorization':'Bearer '+os.environ['ADMIN_TOKEN']}
@pytest.fixture
def c(tmp_path):
    with TestClient(create_app('sqlite:///'+str(tmp_path/'test.db'))) as client:yield client

def make(c,name='Finance',**opts):
    a=c.post('/admin/apps',headers=A,json={'name':name,**opts}).json(); k=c.post(f'/admin/apps/{a["id"]}/keys',headers=A).json();return a,k,{'Authorization':'Bearer '+k['key']}
def msg(c,h,content='hello',**opts):return c.post('/v1/chat/completions',headers=h,json={'messages':[{'role':'user','content':content}],**opts})
def test_health(c):
    assert c.get('/health').status_code==200 and c.get('/ready').status_code==200
    assert c.get('/').status_code==200 and c.get('/admin/apps').status_code==401

def test_basic_and_usage(c):
    a,k,h=make(c); r=msg(c,h);assert r.status_code==200 and r.json()['demo']
    assert c.get('/v1/usage',headers=h).json()['requests']==1
    assert c.get('/admin/summary',headers=A).json()['success']==1
    assert len(c.get('/admin/requests',headers=A).json()[0]['attempts'])==1
    assert 'key' not in c.get('/admin/keys',headers=A).json()[0]

def test_fallback(c):
    a,k,h=make(c);r=msg(c,h,'[simulate-503]');assert r.status_code==200 and r.json()['model']=='demo-backup'
    assert c.get('/admin/summary',headers=A).json()['fallbacks']==1
    assert c.get('/admin/models',headers=A).json()[0]['cooldown']

def test_explicit_no_fallback(c):
    a,k,h=make(c); assert msg(c,h,'[simulate-503]',model='demo-primary').status_code==503

def test_quota_shared(c):
    a,k,h=make(c,rpm=1);assert msg(c,h).status_code==200
    k2=c.post(f'/admin/apps/{a["id"]}/keys',headers=A).json();assert msg(c,{'Authorization':'Bearer '+k2['key']}).status_code==429

def test_token_quota(c):
    a,k,h=make(c,daily_tokens=10);assert msg(c,h).status_code==429

def test_rotate_and_revoke(c):
    a,k,h=make(c); n=c.post(f'/admin/keys/{k["id"]}/rotate',headers=A).json();assert msg(c,h).status_code==401
    h2={'Authorization':'Bearer '+n['key']};assert msg(c,h2).status_code==200
    c.post(f'/admin/keys/{n["id"]}/revoke',headers=A);assert msg(c,h2).status_code==401

def test_isolation_and_cache(c):
    a,k,h=make(c,cache=True);b,k2,h2=make(c,'PulseWatch',cache=True);h['X-Cache-Public']='true';h2['X-Cache-Public']='true'
    assert not msg(c,h).json()['gateway']['cache_hit'];assert msg(c,h).json()['gateway']['cache_hit'];assert not msg(c,h2).json()['gateway']['cache_hit']
    assert c.get('/v1/usage',headers=h2).json()['requests']==1
    assert c.get('/admin/apps',headers=h).status_code==401

def test_prompt_isolation(c):
    a,k,h=make(c);b,k2,h2=make(c,'PulseWatch');p={'app_id':a['id'],'name':'summary','template':'Summarise facts'}
    assert c.post('/admin/prompts',headers=A,json=p).json()['version']==1
    assert c.post('/admin/prompts',headers=A,json=p).json()['version']==2
    assert c.get('/v1/prompts/summary/1',headers=h).status_code==200
    assert c.get('/v1/prompts/summary/1',headers=h2).status_code==404

def test_stream(c):
    a,k,h=make(c);r=msg(c,h,stream=True);assert r.status_code==200 and 'data: [DONE]' in r.text
    assert c.get('/v1/usage',headers=h).json()['success']==1

def test_bad_request(c):
    a,k,h=make(c); assert msg(c,h,model='missing').status_code==400;assert msg(c,h,max_tokens=5000).status_code==422
    assert c.post('/v1/chat/completions',headers=h,content='x'*140000).status_code==413

def test_eval_and_metrics(c):
    r=c.post('/admin/evaluations',headers=A,json={});assert r.json()['result']['passed']==2
    assert 'gateway_requests' in c.get('/metrics',headers=A).text
    assert c.get('/metrics').status_code==401

def test_advisor(c):
    a,k,h=make(c);assert c.post('/v1/optimisation',headers=h).json()['demo']

@pytest.mark.asyncio
async def test_real_adapter_contract(monkeypatch):
    monkeypatch.setenv('GROQ_API_KEY','test-only')
    def handler(req):
        assert req.url.host=='api.groq.com' and req.headers['authorization']=='Bearer test-only'
        assert b'configured-model' in req.content
        return httpx.Response(200,json={'choices':[{'message':{'content':'test'}}],'usage':{'prompt_tokens':2,'completion_tokens':1}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        r=await Compatible(client).generate(Model('alias','groq','configured-model'),{'messages':[{'role':'user','content':'test'}],'stream':False});assert r['choices'][0]['message']['content']=='test'
