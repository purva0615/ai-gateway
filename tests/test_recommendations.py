import pytest
from test_client_analytics import setup, seed, ADMIN
from gateway import analytics as an
from gateway.db import Counter, Application

URL='/v1/recommendations'
PARAMS={'start':'2025-01-01','end':'2025-01-04'}

def get_rec(setup):
    c,_,_,h,*_=setup
    r=c.get(URL,headers=h,params=PARAMS)
    assert r.status_code==200,r.text
    return r.json()

def codes(setup):
    return {r['code']:r for r in get_rec(setup)['recommendations']}

def test_empty(setup):
    d=get_rec(setup)
    assert d['mode']=='advisory' and d['llm_calls']==0
    assert list(codes(setup))==['insufficient_real_usage']

def test_tenant_and_auth(setup):
    c,_,aid,h,other,oh=setup
    seed(setup,aid=other,attempts=[{'model':'private-other','input_tokens':999}]*20)
    assert get_rec(setup)['app_id']==aid
    assert list(codes(setup))==['insufficient_real_usage']
    assert c.get(URL,params=PARAMS).status_code==401
    assert c.get(URL,params=PARAMS,headers=ADMIN).status_code==401
    assert c.get(URL,params=PARAMS,headers=oh).json()['app_id']==other

@pytest.mark.parametrize('params',[{'days':32},{'days':0},{'start':'2025-01-01'},{'start':'2025-01-04','end':'2025-01-01'}])
def test_invalid(setup,params):
    c,_,_,h,*_=setup
    assert c.get(URL,headers=h,params=params).status_code in (400,422)

def test_demo_not_real_evidence(setup):
    seed(setup,attempts=[{'provider':'demo','input_tokens':1,'output_tokens':10000}]*30)
    d=codes(setup)
    assert 'output_review' not in d and 'context_review' not in d
    assert d['insufficient_real_usage']['evidence']['demo_attempts']==30

def test_output_review(setup):
    seed(setup,attempts=[{'input_tokens':100,'output_tokens':400}]*20)
    d=codes(setup)
    assert d['output_review']['evidence']['output_share_pct']==80
    assert 'insufficient_real_usage' not in d
    assert 'context_review' not in d

def test_context_review(setup):
    seed(setup,attempts=[{'input_tokens':1200,'output_tokens':50}]*20)
    assert 'context_review' in codes(setup)

def test_small_sample_no_output_review(setup):
    seed(setup,attempts=[{'input_tokens':10,'output_tokens':10000}]*19)
    assert 'output_review' not in codes(setup)

def test_cache_policy(setup):
    seed(setup,cached=True)
    r=codes(setup)['cache_observed']
    assert r['evidence']['cache_enabled_now'] is False
    assert 'Never enable caching for private content' in r['limitation']

def test_accounting(setup):
    seed(setup,attempts=[{'reserved_tokens':100,'app_accounted_tokens':20,'trusted_total_tokens':20},{'status':'reserved','reserved_tokens':20,'app_accounted_tokens':20},{}])
    d=codes(setup)
    assert d['released_reservations']['evidence']['released_tokens_known_subtotal']==80
    assert d['accounting_coverage']['evidence']=={'missing_reservation_attempts':1,'unsettled_attempts':1}
    assert 'not reduced inference' in d['released_reservations']['limitation']

def test_retry_model_and_cost(setup):
    seed(setup,attempts=[{'status':'upstream_503'},{'provider':'gemini','model':'second','cost':.01}])
    seed(setup,attempts=[{}])
    d=codes(setup)
    assert 'retry_review' in d and 'model_experiment' in d
    assert d['cost_coverage']['evidence']=={'known_attempts':1,'unknown_attempts':1}

def test_estimated(setup):
    seed(setup,attempts=[{'estimated':True,'output_tokens':10000}]*20)
    d=codes(setup)
    assert 'estimated_usage' in d and 'output_review' not in d

def test_latency(setup):
    for _ in range(20): seed(setup,latency=3000)
    assert codes(setup)['latency_review']['evidence']['request_p95_ms']==3000

def test_quota_pressure_and_no_quota_change(setup):
    from datetime import datetime, timezone
    c,app,aid,h,*_=setup
    now=datetime.now(timezone.utc)
    with app.state.session.begin() as s:
        a=s.get(Application,aid)
        s.add(Counter(id=aid+':day:'+now.strftime('%Y%m%d'),value=a.daily_tokens))
        s.add(Counter(id=aid+':month:'+now.strftime('%Y%m'),value=a.monthly_tokens))
    before=c.get('/v1/telemetry',headers=h).json()['quota_snapshot']
    d=codes(setup)
    assert 'quota_day' in d and 'quota_month' in d
    after=c.get('/v1/telemetry',headers=h).json()['quota_snapshot']
    assert before['day']==after['day'] and before['month']==after['month']

def test_bounded(setup,monkeypatch):
    seed(setup);seed(setup);monkeypatch.setattr(an,'MAX_REQUESTS',1)
    c,_,_,h,*_=setup
    assert c.get(URL,headers=h,params=PARAMS).status_code==400

def test_cached_status_counts(setup):
    seed(setup,cached=True);seed(setup);seed(setup,status='failed')
    c,_,_,h,*_=setup
    s=c.get('/v1/analytics/usage',headers=h,params=PARAMS).json()['summary']
    assert s['successful_requests']==2 and s['successful_cached_requests']==1 and s['successful_non_cached_requests']==1
    assert s['statuses']=={'success':2,'failed':1}

def test_no_provider_calls(setup,monkeypatch):
    _,app,*_=setup
    async def forbidden(*a,**kw): raise AssertionError('inference forbidden')
    for adapter in app.state.adapters.values():
        monkeypatch.setattr(adapter,'generate',forbidden)
        monkeypatch.setattr(adapter,'stream',forbidden)
    assert get_rec(setup)['llm_calls']==0
