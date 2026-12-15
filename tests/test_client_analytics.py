from datetime import date, datetime, timedelta, timezone
import json
import pytest
from fastapi.testclient import TestClient
from gateway import analytics as an
from gateway.main import create_app
from gateway.db import RequestLog, Attempt

URL='/v1/analytics/usage'
ADMIN={'Authorization':'Bearer test-admin-token-0000000000000000000000'}
@pytest.fixture
def setup(tmp_path,monkeypatch):
    for k in ('DATABASE_URL','REDIS_URL','MODELS_JSON'):
        monkeypatch.delenv(k,raising=False)
    for k,v in {'APP_ENV':'development','ADMIN_TOKEN':ADMIN['Authorization'][7:], 'SEMANTIC_CACHE':'0','SEMANTIC_CACHE_REUSE':'0','EMBEDDING_FREE_CONFIRMED':'0'}.items():
        monkeypatch.setenv(k,v)
    app=create_app('sqlite:///'+str(tmp_path/'analytics.db'))
    with TestClient(app) as c:
        def make(name):
            r=c.post('/admin/apps',headers=ADMIN,json={'name':name});assert r.status_code==201
            aid=r.json()['id'];r=c.post('/admin/apps/'+aid+'/keys',headers=ADMIN);assert r.status_code==201
            return aid,{'Authorization':'Bearer '+r.json()['key']}
        aid,h=make('owner');other,oh=make('other')
        yield c,app,aid,h,other,oh

def seed(setup, aid=None, day='2025-01-02', **kw):
    _,app,owner,*_=setup
    attempts=kw.pop('attempts',[])
    defaults=dict(requested='auto',status='success',latency=100,cached=False,created=day+'T12:00:00.000+00:00')
    with app.state.session.begin() as s:
        r=RequestLog(app_id=aid or owner,**(defaults|kw));s.add(r);s.flush()
        for values in attempts:
            base=dict(provider='groq',model='g',status='success',latency=20,input_tokens=10,output_tokens=5,estimated=False,created=r.created)
            s.add(Attempt(request_id=r.id,**(base|values)))
        return r.id

def get(setup,**params):
    c,_,_,h,*_=setup
    r=c.get(URL,headers=h,params={'start':'2025-01-01','end':'2025-01-04',**params});assert r.status_code==200,r.text
    return r.json()

def test_empty(setup):
    d=get(setup);s=d['summary'];assert s['requests']==0 and s['success_rate'] is None
    assert s['successful_latency']['p95_ms'] is None
    assert s['accounting']['reserved_tokens']['total'] is None
    assert len(d['daily'])==3 and d['previous_period']['summary']['requests']==0

def test_auth_and_tenant(setup):
    c,_,aid,h,other,oh=setup
    seed(setup,attempts=[{}]);seed(setup,aid=other,attempts=[{'model':'private-other-model','input_tokens':999}])
    d=get(setup);assert d['app_id']==aid and d['summary']['requests']==1
    assert 'private-other-model' not in json.dumps(d)
    assert c.get(URL).status_code==401
    assert c.get(URL,headers=ADMIN).status_code==401
    assert c.get(URL,headers=oh,params={'start':'2025-01-01','end':'2025-01-04'}).json()['summary']['tokens']['reported']['input_tokens']==999

def test_dates_and_previous(setup):
    for day in ('2024-12-29','2024-12-31','2025-01-01','2025-01-03','2025-01-04'):
        seed(setup,day=day)
    d=get(setup);assert d['summary']['requests']==2
    assert [x['requests'] for x in d['daily']]==[1,0,1]
    assert d['previous_period']['summary']['requests']==2
    assert get(setup,compare='false')['previous_period'] is None

@pytest.mark.parametrize('params',[{'start':'2025-01-01'},{'end':'2025-01-04'}, {'start':'2025-01-04','end':'2025-01-01'}, {'start':'2025-01-01','end':'2025-03-01'}, {'days':32}, {'days':0}, {'start':'bad'}, {'days':7,'start':'2025-01-01','end':'2025-01-02'}, {'start':'0001-01-01','end':'0001-01-02'}])
def test_invalid_range(setup,params):
    c,_,_,h,*_=setup;assert c.get(URL,headers=h,params=params).status_code in (400,422)

def test_default_period():
    assert an.period(today=date(2025,1,7))==(date(2025,1,1),date(2025,1,8))
    assert an.period(days=1,today=date(2025,1,7))==(date(2025,1,7),date(2025,1,8))

def test_accounting_and_tokens(setup):
    seed(setup,attempts=[{'reserved_tokens':50,'app_accounted_tokens':15,'provider_accounted_tokens':50,'trusted_total_tokens':15}, {'provider':'demo','estimated':True,'reserved_tokens':40,'app_accounted_tokens':40,'provider_accounted_tokens':40}, {'estimated':True}, {'status':'reserved','reserved_tokens':30,'app_accounted_tokens':30,'provider_accounted_tokens':30}, {'status':'upstream_timeout','reserved_tokens':20,'app_accounted_tokens':20,'provider_accounted_tokens':20}, {'reserved_tokens':10,'app_accounted_tokens':15,'provider_accounted_tokens':15,'trusted_total_tokens':15}])
    s=get(setup)['summary'];a=s['accounting'];t=s['tokens']
    assert t['reported']['input_tokens']==20 and t['estimated']['input_tokens']==10 and t['demo']['input_tokens']==10
    assert a['reserved_tokens']=={'total':150,'known':5,'unknown':1}
    assert a['released_tokens']['total']==35 and a['overage_tokens']['total']==5
    assert a['unsettled_attempts']==1 and a['trusted_total_tokens']['total']==30
    assert a['accounted_without_trusted_total']['total']==90

def test_reliability_latency_and_coverage(setup):
    seed(setup,latency=10,streamed=True,first_output_ms=3,outcome='success',cache_state='miss')
    seed(setup,latency=30,streamed=False,cached=True,cache_state='exact_hit')
    seed(setup,status='failed',latency=900,outcome='quota_rejected',quota_scope='application_daily_tokens')
    seed(setup,status='pending',latency=0)
    s=get(setup)['summary'];assert s['success_rate']==2/3 and s['success_rate_denominator']==3
    assert s['successful_latency']=={'samples':2,'avg_ms':20.0,'p50_ms':10,'p95_ms':30,'p99_ms':30}
    assert s['first_output_latency']['p95_ms']==3 and s['coverage']['streamed']==2
    assert s['cache_hits']==1 and s['known_non_bypass_cache_hit_rate']==.5
    assert s['quota_scopes']=={'application_daily_tokens':1}

def test_breakdowns_and_price(setup):
    seed(setup,prompt_name='runtime',prompt_version=1,prompt_template_sha256='a'*64,attempts=[{'status':'upstream_503'},{'provider':'gemini','model':'second','cost':.001}])
    seed(setup,prompt_name='runtime',prompt_version=2,prompt_template_sha256='b'*64,attempts=[{'provider':'gemini','model':'second','cost':None}])
    d=get(setup);assert d['summary']['multi_attempt_requests']==1 and d['summary']['cross_model_attempt_requests']==1
    assert len(d['models'])==2 and len(d['providers'])==2 and len(d['prompts'])==2
    assert d['summary']['configured_price_estimate_usd']=={'total':.001,'known':1,'unknown':1}

def test_request_cap(setup,monkeypatch):
    seed(setup);seed(setup);monkeypatch.setattr(an,'MAX_REQUESTS',1)
    c,_,_,h,*_=setup;assert c.get(URL,headers=h,params={'start':'2025-01-01','end':'2025-01-04'}).status_code==400

def test_attempt_cap(setup,monkeypatch):
    seed(setup,attempts=[{},{}]);monkeypatch.setattr(an,'MAX_ATTEMPTS',1)
    c,_,_,h,*_=setup;assert c.get(URL,headers=h,params={'start':'2025-01-01','end':'2025-01-04'}).status_code==400

def test_read_only_accounting(setup):
    c,_,_,h,*_=setup
    before=c.get('/v1/telemetry',headers=h).json()['quota_snapshot']
    get(setup);after=c.get('/v1/telemetry',headers=h).json()['quota_snapshot']
    assert before['day']==after['day'] and before['month']==after['month']
