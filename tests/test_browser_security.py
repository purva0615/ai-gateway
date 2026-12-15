"""Offline server/browser-boundary and credential-safe smoke regression tests."""
import asyncio
import json
import logging
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.responses import JSONResponse

from gateway import main
from gateway.browser_security import BrowserSecurity
from scripts import smoke
from test_production_security import configure_production, mock_database, fake_redis

ADMIN = 'test-admin-token-0000000000000000000000'
ADMIN_HEADERS = {'Authorization': 'Bearer ' + ADMIN}
MARKER = 'PRIVATE_TEST_VALUE_DO_NOT_ECHO'


@pytest.fixture
def local_gateway(monkeypatch, tmp_path):
    for k in ('DATABASE_URL', 'REDIS_URL', 'GROQ_API_KEY', 'GEMINI_API_KEY', 'OPENAI_API_KEY'):
        monkeypatch.delenv(k, raising=False)
    for k, v in {'APP_ENV':'development', 'ADMIN_TOKEN':ADMIN, 'MODELS_JSON':'[]',
                 'ABUSE_DISTRIBUTED':'0', 'AUTO_CREATE_SCHEMA':'1', 'REPORT_SCHEDULER_ENABLED':'0',
                 'SEMANTIC_CACHE':'0', 'SEMANTIC_CACHE_REUSE':'0'}.items():
        monkeypatch.setenv(k,v)
    with TestClient(main.create_app('sqlite:///'+str(tmp_path/'browser.db'))) as client:
        yield client


@pytest.mark.parametrize('path,status', [('/',200),('/client',200),('/health',200),('/ready',200),
    ('/admin/apps',401),('/v1/usage',401),('/metrics',401),('/not-found',404)])
def test_no_store_and_browser_headers(local_gateway, path, status):
    r = local_gateway.get(path)
    assert r.status_code == status
    assert r.headers['cache-control'] == 'no-store'
    assert r.headers['cross-origin-opener-policy'] == 'same-origin'
    assert r.headers['x-content-type-options'] == 'nosniff'
    assert r.headers['x-frame-options'] == 'DENY'
    assert r.headers['referrer-policy'] == 'no-referrer'
    assert 'camera=()' in r.headers['permissions-policy']
    csp=r.headers['content-security-policy']
    assert "frame-ancestors 'none'" in csp and "base-uri 'none'" in csp
    assert 'unsafe-inline' not in csp and 'unsafe-eval' not in csp
    assert 'access-control-allow-origin' not in r.headers
    assert 'set-cookie' not in r.headers
    assert 'strict-transport-security' not in r.headers
    assert 'x-request-id' in r.headers


@pytest.mark.parametrize('headers', [
    {'Origin':'https://other.invalid'}, {'Origin':'null'}, {'Origin':'http://testserver.evil.invalid'},
    {'Origin':'https://testserver'}, {'Origin':'http://testserver:8000'},
    {'Origin':'http://testserver/'}, {'Origin':'http://name@testserver'},
    {'Origin':'http://testserver:0'}, {'Origin':'http://testserver?'}, {'Origin':'http://testserver#'},
    {'Sec-Fetch-Site':'cross-site'}, {'Sec-Fetch-Site':'same-site'},
    {'Sec-Fetch-Site':'invalid'}, {'Origin':'http://testserver','Sec-Fetch-Site':'cross-site'},
])
def test_cross_origin_browser_rejected(local_gateway, headers):
    r=local_gateway.get('/admin/apps',headers={**ADMIN_HEADERS,**headers})
    assert r.status_code==403
    assert r.json()['error']['message']=='Cross-origin browser request denied'
    assert r.headers['cache-control']=='no-store' and 'x-request-id' in r.headers
    assert 'access-control-allow-origin' not in r.headers


def test_browser_and_service_clients_still_authorized(local_gateway):
    for extra in ({}, {'Origin':'http://testserver', 'Sec-Fetch-Site':'same-origin'},
                  {'Origin':'http://testserver:80'}, {'Sec-Fetch-Site':'none'}):
        assert local_gateway.get('/admin/apps',headers={**ADMIN_HEADERS,**extra}).status_code==200
    app=local_gateway.post('/admin/apps',headers=ADMIN_HEADERS,json={'name':'BrowserTest'}).json()
    key=local_gateway.post('/admin/apps/'+app['id']+'/keys',headers=ADMIN_HEADERS).json()['key']
    h={'Authorization':'Bearer '+key}
    assert local_gateway.get('/v1/usage',headers=h).status_code==200
    assert local_gateway.get('/v1/usage',headers={**h,'Origin':'https://other.invalid'}).status_code==403
    assert local_gateway.get('/admin/apps',headers=h).status_code==401


def test_cross_origin_preflight_denied(local_gateway):
    r=local_gateway.options('/v1/chat/completions',headers={'Origin':'https://other.invalid',
        'Access-Control-Request-Method':'POST','Access-Control-Request-Headers':'authorization,content-type'})
    assert r.status_code==403 and 'access-control-allow-origin' not in r.headers
    assert 'access-control-allow-headers' not in r.headers


def test_duplicate_origin_and_fetch_metadata_denied(local_gateway):
    for name,value in [('Origin','http://testserver'),('Sec-Fetch-Site','same-origin')]:
        r=local_gateway.get('/admin/apps',headers=[*ADMIN_HEADERS.items(),(name,value),(name,value)])
        assert r.status_code==403


def test_early_body_rejection_has_headers(local_gateway):
    r=local_gateway.post('/v1/chat/completions',content=b'x'*(128*1024+1))
    assert r.status_code==413
    assert r.headers['cache-control']=='no-store' and r.headers['cross-origin-opener-policy']=='same-origin'


def test_development_docs_kept(local_gateway):
    assert local_gateway.get('/health').json()['docs_enabled'] is True
    for path in ('/docs','/redoc','/openapi.json'):
        r=local_gateway.get(path)
        assert r.status_code==200 and r.headers['cache-control']=='no-store'


def production_app(monkeypatch,tmp_path):
    configure_production(monkeypatch)
    mock_database(monkeypatch,tmp_path)
    fake_redis(monkeypatch)
    return main.create_app()


def test_production_docs_disabled_and_hsts(monkeypatch,tmp_path):
    app=production_app(monkeypatch,tmp_path)
    with TestClient(app,base_url='https://testserver') as client:
        assert client.get('/health').json()['docs_enabled'] is False
        for path in ('/docs','/redoc','/openapi.json','/docs/oauth2-redirect'):
            r=client.get(path)
            assert r.status_code==404 and r.headers['strict-transport-security']=='max-age=31536000'
            assert "frame-ancestors 'none'" in r.headers['content-security-policy']
        for path in ('/','/client','/health'):
            r=client.get(path)
            assert r.status_code==200 and r.headers['strict-transport-security']=='max-age=31536000'
            assert r.headers['cache-control']=='no-store'


def test_production_origin_external_tls_not_forwarded_header(monkeypatch,tmp_path):
    app=production_app(monkeypatch,tmp_path)
    @app.get('/v1/browser-fixture')
    def fixture(): return {'ok':True}
    with TestClient(app,base_url='http://testserver') as c:
        assert c.get('/v1/browser-fixture',headers={'Origin':'https://testserver','Sec-Fetch-Site':'same-origin'}).status_code==200
        assert c.get('/v1/browser-fixture',headers={'Origin':'http://testserver'}).status_code==403
        assert c.get('/v1/browser-fixture',headers={'Origin':'https://other.invalid','X-Forwarded-Host':'other.invalid'}).status_code==403


def test_production_error_response_and_logs_sanitized(monkeypatch,tmp_path,caplog):
    app=production_app(monkeypatch,tmp_path)
    @app.get('/v1/browser-fixture')
    def fail(): raise RuntimeError(MARKER)
    with TestClient(app) as c, caplog.at_level(logging.WARNING):
        r=c.get('/v1/browser-fixture')
        assert r.status_code==500 and r.json()['error']['message']=='Internal server error'
        assert MARKER not in r.text and MARKER not in caplog.text
        assert 'Unhandled production HTTP failure (RuntimeError)' in caplog.text
        assert r.headers['cache-control']=='no-store' and 'x-request-id' in r.headers


@pytest.mark.asyncio
async def test_partial_response_never_becomes_success(caplog):
    async def downstream(scope,receive,send):
        await send({'type':'http.response.start','status':200,'headers':[]})
        await send({'type':'http.response.body','body':b'partial','more_body':True})
        raise RuntimeError(MARKER)
    sent=[]
    async def send(m): sent.append(m)
    async def receive(): return {'type':'http.disconnect'}
    scope={'type':'http','path':'/v1/chat/completions','headers':[]}
    with caplog.at_level(logging.WARNING), pytest.raises(RuntimeError,match='Production response interrupted') as exc:
        await BrowserSecurity(downstream,production=True)(scope,receive,send)
    assert MARKER not in str(exc.value) and MARKER not in caplog.text
    assert [m['type'] for m in sent]==['http.response.start','http.response.body']
    assert sent[-1]['more_body'] is True


@pytest.mark.asyncio
async def test_cancellation_propagates():
    async def downstream(*_): raise asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await BrowserSecurity(downstream,production=True)({'type':'http','path':'/v1/usage','headers':[]},None,None)


@pytest.mark.parametrize('url', ['http://localhost:8000','https://example.invalid:8000',
    'http://127.0.0.1.example.invalid:8000','http://127.0.0.1:8000@other.invalid:80',
    'http://user:pass@127.0.0.1:8000','http://127.0.0.1:8000/path','http://127.0.0.1:8000?x=1',
    'http://127.0.0.1:8000#fragment','ftp://127.0.0.1:8000','http://127.0.0.1',
    'http://127.0.0.1:0','http://127.0.0.1:65536',' http://127.0.0.1:8000',
    'http://127.0.0.1:8000\n', '//127.0.0.1:8000', 'http://2130706433:8000'])
def test_smoke_rejects_nonliteral_or_unsafe_destinations(url):
    with pytest.raises(smoke.SmokeFailure) as exc: smoke.loopback_url(url)
    assert url not in str(exc.value)


@pytest.mark.parametrize('url,expected',[('http://127.0.0.1:8000/','http://127.0.0.1:8000'),
    ('https://127.0.0.1:8443','https://127.0.0.1:8443'),('http://[::1]:8000','http://[::1]:8000')])
def test_smoke_accepts_explicit_loopback(url,expected):
    assert smoke.loopback_url(url)==expected


def test_smoke_invalid_url_before_credential_read(monkeypatch,capsys):
    monkeypatch.setenv('GATEWAY_URL','https://'+MARKER+'.invalid:443')
    monkeypatch.delenv('ADMIN_TOKEN',raising=False)
    read=Mock(side_effect=AssertionError('must not read'))
    client=Mock(side_effect=AssertionError('must not connect'))
    monkeypatch.setattr(smoke.pathlib.Path,'read_text',read)
    monkeypatch.setattr(smoke.httpx,'Client',client)
    assert smoke.main()==1
    read.assert_not_called();client.assert_not_called()
    assert MARKER not in capsys.readouterr().out


def test_smoke_client_disables_proxy_and_redirect(monkeypatch,capsys):
    monkeypatch.setenv('GATEWAY_URL','http://127.0.0.1:8000')
    monkeypatch.setenv('ADMIN_TOKEN',ADMIN)
    factory=Mock(return_value=Mock())
    factory.return_value.__enter__=Mock(return_value=object())
    factory.return_value.__exit__=Mock(return_value=False)
    monkeypatch.setattr(smoke.httpx,'Client',factory)
    monkeypatch.setattr(smoke,'run_smoke',Mock(return_value=2))
    assert smoke.main()==0
    assert factory.call_args.kwargs['trust_env'] is False
    assert factory.call_args.kwargs['follow_redirects'] is False
    assert ADMIN not in capsys.readouterr().out


def test_smoke_health_redirect_no_credentials_sent():
    seen=[]
    def handler(r):
        seen.append(r)
        return httpx.Response(307,headers={'Location':'https://other.invalid'})
    with httpx.Client(base_url='http://127.0.0.1:8000',transport=httpx.MockTransport(handler),follow_redirects=False,trust_env=False) as c:
        with pytest.raises(smoke.SmokeFailure):smoke.run_smoke(c,ADMIN)
    assert len(seen)==1 and seen[0].url.path=='/health' and 'authorization' not in seen[0].headers


def test_smoke_real_local_demo_and_revocation(local_gateway):
    assert smoke.run_smoke(local_gateway,ADMIN)==2
    records=local_gateway.get('/admin/keys',headers=ADMIN_HEADERS).json()
    assert len(records)==1 and records[0]['revoked'] is True and 'key' not in records[0]


@pytest.mark.parametrize('failure,revoke_failure',[(True,False),(True,True),(False,True)])
def test_smoke_failure_revokes_and_reports_both_safely(failure,revoke_failure):
    seen=[]
    app_id='a'*32; key_id='b'*32
    def handler(r):
        seen.append(r.url.path)
        p=r.url.path
        if p=='/health': return httpx.Response(200,json={'mode':'local-demo'})
        if p=='/admin/apps':return httpx.Response(200,json={'id':app_id})
        if p.endswith('/keys'):return httpx.Response(200,json={'id':key_id,'key':'fixture-key'})
        if p.endswith('/revoke'):
            if revoke_failure:return httpx.Response(500,text=MARKER)
            return httpx.Response(200,json={})
        if p=='/v1/usage':return httpx.Response(401 if seen[-2].endswith('/revoke') else 200,json={'requests':2})
        if failure:raise RuntimeError(MARKER)
        model='demo-primary' if len([p for p in seen if p=='/v1/chat/completions'])==1 else 'demo-backup'
        return httpx.Response(200,json={'demo':True,'model':model})
    with httpx.Client(base_url='http://127.0.0.1:8000',transport=httpx.MockTransport(handler),trust_env=False) as c:
        with pytest.raises(smoke.SmokeFailure) as exc:smoke.run_smoke(c,ADMIN)
    assert '/admin/keys/'+key_id+'/revoke' in seen
    text=str(exc.value)
    assert MARKER not in text and ADMIN not in text
    assert ('revocation verification failed' in text)==revoke_failure
    if failure: assert 'RuntimeError' in text


@pytest.mark.asyncio
async def test_browser_origin_rejection_before_downstream_or_body():
    downstream=Mock(side_effect=AssertionError('route must not run'))
    receive=Mock(side_effect=AssertionError('body must not be read'))
    sent=[]
    async def send(m):sent.append(m)
    scope={'type':'http','path':'/v1/chat/completions','headers':[(b'host',b'testserver'),(b'origin',b'https://other.invalid')]}
    await BrowserSecurity(downstream,production=True)(scope,receive,send)
    downstream.assert_not_called();receive.assert_not_called()
    assert sent[0]['status']==403
    assert dict(sent[0]['headers'])[b'strict-transport-security']==b'max-age=31536000'


@pytest.mark.asyncio
async def test_overload_response_retains_security_and_retry_headers():
    from gateway.abuse import AdmissionGate, AbusePolicy
    downstream=Mock(side_effect=AssertionError('route must not run'))
    policy=AbusePolicy()
    gate=AdmissionGate(downstream,policy)
    gate.active['inference']=policy.inference_concurrency
    sent=[]
    async def send(m):sent.append(m)
    receive=Mock(side_effect=AssertionError('body must not be read'))
    await BrowserSecurity(gate,production=True)({'type':'http','path':'/v1/chat/completions','headers':[]},receive,send)
    downstream.assert_not_called();receive.assert_not_called()
    assert sent[0]['status']==503
    h=dict(sent[0]['headers'])
    assert h[b'retry-after']==b'2' and h[b'cache-control']==b'no-store'
    assert h[b'cross-origin-opener-policy']==b'same-origin' and h[b'strict-transport-security']==b'max-age=31536000'
