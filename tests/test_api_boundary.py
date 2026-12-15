"""Offline API-boundary checks; no provider credentials or remote services."""
import asyncio
import json
import os
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from starlette.datastructures import Headers

os.environ.setdefault('ADMIN_TOKEN', 'test-admin-token-0000000000000000000000')
os.environ.setdefault('DATA_DIR', '/tmp/ai-gateway-tests')
from gateway.api_boundary import APIBoundary, MAX_BODY_BYTES, bearer_token
from gateway.config import Model
from gateway.main import create_app
from gateway.providers import Demo

ADMIN = 'boundary-test-admin-token-00000000000000000000'
URL = '/v1/chat/completions'
MARKER = 'PRIVATE_INPUT_DO_NOT_ECHO_123'
TOOL = {'type': 'function', 'function': {'name': 'calculate_savings', 'parameters': {'type':'object'}}}
BODY = {'messages': [{'role':'user','content':'hello'}]}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    for key in ('DATABASE_URL','REDIS_URL','MODELS_JSON','GROQ_API_KEY','GEMINI_API_KEY','OPENAI_API_KEY'):
        monkeypatch.delenv(key, raising=False)
    for key, value in {'APP_ENV':'development','AUTO_CREATE_SCHEMA':'1','REPORT_SCHEDULER_ENABLED':'0',
                       'SEMANTIC_CACHE':'0','SEMANTIC_CACHE_REUSE':'0','EMBEDDING_FREE_CONFIRMED':'0',
                       'ADMIN_TOKEN':ADMIN}.items():
        monkeypatch.setenv(key, value)
    demo = Demo()
    generate = AsyncMock(wraps=demo.generate)
    monkeypatch.setattr(demo, 'generate', generate)
    registry = {'demo-primary': Model('demo-primary','demo','demo-primary',tools=True,json_output=True)}
    with TestClient(create_app('sqlite:///'+str(tmp_path/'boundary.db'), registry=registry, provider_override={'demo':demo})) as client:
        admin = {'Authorization':'Bearer '+ADMIN}
        app = client.post('/admin/apps', headers=admin, json={'name':'boundary-tests'}).json()
        key = client.post('/admin/apps/'+app['id']+'/keys',headers=admin).json()['key']
        yield client, {'Authorization':'Bearer '+key}, generate


async def exercise(chunks, headers=(), max_bytes=MAX_BODY_BYTES, timeout=1, slow=False):
    """Direct ASGI harness: dishonest lengths and disconnects bypass HTTP parser."""
    sent, calls = [], []
    queue = iter(chunks)
    received = 0
    async def receive():
        nonlocal received
        received += 1
        if slow:
            await asyncio.sleep(10)
        return next(queue)
    async def send(message):
        sent.append(message)
    async def downstream(scope, receive, send):
        calls.append(await receive())
        await send({'type':'http.response.start','status':200,'headers':[]})
        await send({'type':'http.response.body','body':b'ok'})
    await APIBoundary(downstream,max_bytes=max_bytes,timeout=timeout)(
        {'type':'http','method':'POST','path':URL,'headers':list(headers)},receive,send)
    return sent, calls, received


def chunk(data, more=False):
    return {'type':'http.request','body':data,'more_body':more}


@pytest.mark.asyncio
@pytest.mark.parametrize('headers,chunks,status,reads',[
    ([],[chunk(b'a'*8,True),chunk(b'b'*9,True),chunk(b'never')],413,2),
    ([(b'content-length',b'1')],[chunk(b'a'*17)],413,1),
    ([(b'content-length',b'17')],[],413,0),
    ([(b'content-length',b'-1')],[],400,0),
    ([(b'content-length',b'abc')],[],400,0),
    ([(b'content-length',b'1'),(b'content-length',b'1')],[],400,0),
    ([(b'content-length',b'1')],[chunk(b'xx')],400,1),
])
async def test_rejected_body_never_routes(headers,chunks,status,reads):
    sent,calls,count = await exercise(chunks,headers,max_bytes=16)
    assert sent[0]['status']==status
    assert not calls and count==reads
    assert dict(sent[0]['headers'])[b'cache-control']==b'no-store'
    assert dict(sent[0]['headers'])[b'x-content-type-options']==b'nosniff'


@pytest.mark.asyncio
async def test_exact_limit_replays_once():
    body=b'"'+b'a'*14+b'"'
    sent,calls,count=await exercise([chunk(body[:7],True),chunk(body[7:])],max_bytes=16)
    assert sent[0]['status']==200 and calls==[chunk(body)] and count==2


@pytest.mark.asyncio
async def test_disconnect_never_routes():
    sent,calls,count=await exercise([chunk(b'a',True),{'type':'http.disconnect'}])
    assert not sent and not calls and count==2


@pytest.mark.asyncio
async def test_slow_body_times_out():
    sent,calls,_=await exercise([],timeout=.01,slow=True)
    assert sent[0]['status']==408 and not calls


@pytest.mark.parametrize('raw',[b'Bearer \xff',b'Bearer ',b'Basic abc',b'Bearer abc def',b'Bearer '+b'x'*513,b'Bearer abc\t'])
def test_malformed_bearer(raw):
    assert bearer_token(Headers(raw=[(b'authorization',raw)]))==''


def test_duplicate_and_case_insensitive_bearer():
    assert bearer_token(Headers(raw=[(b'authorization',b'Bearer one'),(b'authorization',b'Bearer two')]))==''
    assert bearer_token(Headers(raw=[(b'authorization',b'bearer valid-key')]))=='valid-key'


def test_non_ascii_admin_returns_401(setup):
    c,_,_=setup
    r=c.get('/admin/apps',headers=[(b'authorization',b'Bearer \xff')])
    assert r.status_code==401 and r.headers['cache-control']=='no-store'


@pytest.mark.parametrize('change',[
    {'messages':[{'role':MARKER,'content':MARKER}]},
    {'messages':[{'role':'user','content':MARKER,MARKER:True}]},
    {'tools':[{}]},
    {'tools':[{'type':'function','function':{'name':MARKER+'!'}}]},
    {'tools':[{'type':'function','function':{'name':'foo','parameters':[]}}]},
    {'tools':[TOOL,TOOL]},
    {'tools':[TOOL]*33},
    {'tool_choice':'unsupported'},
    {'tool_choice':'required'},
    {'tools':[TOOL],'tool_choice':{'type':'function','function':{'name':'unknown'}}},
    {'response_format':{}},
    {'response_format':{'type':'json_schema','json_schema':{'name':'out','schema':[]}}},
    {'messages':[{'role':'assistant','tool_calls':[{'type':'function','id':'x','function':{'name':'foo','arguments':{}}}]}]},
    {'messages':[{'role':'tool','content':MARKER}]},
    {'max_tokens':MARKER},
])
def test_invalid_payload_is_sanitized_and_no_inference(setup,change):
    c,h,generate=setup
    r=c.post(URL,headers=h,json=BODY|change)
    assert r.status_code==422, r.text
    assert MARKER not in r.text and 'input' not in r.json()['error']
    assert r.headers['cache-control']=='no-store' and r.headers['x-request-id']
    assert generate.await_count==0


@pytest.mark.parametrize('raw',[b'{"secret":"PRIVATE_INPUT_DO_NOT_ECHO_123",',b'{"messages":[{"role":"user","content":"\\ud800"}]}',b'{"temperature":NaN}',b'{"x":'+b'['*45+b'0'+b']'*45+b'}'])
def test_invalid_json_is_sanitized(setup,raw):
    c,h,generate=setup
    r=c.post(URL,headers=h|{'Content-Type':'application/json'},content=raw)
    assert r.status_code==422 and MARKER not in r.text
    assert r.headers['x-request-id'] and generate.await_count==0


def test_chunked_oversize_rejected(setup):
    c,h,generate=setup
    r=c.post(URL,headers=h|{'Content-Type':'application/json'},content=iter([b'a'*65536,b'b'*65536,b'c']))
    assert r.status_code==413 and r.headers['x-request-id'] and generate.await_count==0


def test_valid_tool_metadata_and_stream_compatibility(setup):
    c,h,generate=setup
    r=c.post(URL,headers=h,json=BODY|{'tools':[TOOL],'tool_choice':{'type':'function','function':{'name':'calculate_savings'}}})
    assert r.status_code==200
    call=r.json()['choices'][0]['message']['tool_calls'][0]
    msg={'role':'assistant','content':None,'reasoning':'test','tool_calls':[call], 'extra_content':{'google':{'thought_signature':'opaque'}}}
    r=c.post(URL,headers=h,json={'messages':BODY['messages']+[msg,{'role':'tool','tool_call_id':call['id'],'content':'20000'}]})
    assert r.status_code==200
    assert generate.await_args.args[1]['messages'][1]['extra_content']==msg['extra_content']
    assert c.post(URL,headers=h,json=BODY|{'stream':True}).text.endswith('data: [DONE]\n\n')


def test_valid_json_schema(setup):
    c,h,_=setup
    fmt={'type':'json_schema','json_schema':{'name':'answer','strict':True,'schema':{'type':'object'}}}
    assert c.post(URL,headers=h,json=BODY|{'response_format':fmt}).status_code==200
