from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
import pytest
from sqlalchemy import select, inspect, text
from gateway.db import Counter, BudgetNotification
from gateway import budget_notifications as bn
from test_client_analytics import setup, ADMIN

SET='/v1/notifications/settings'; URL='/v1/notifications'
CFG={'enabled':True,'daily_threshold':50,'monthly_threshold':50}

def configure(setup, **opts):
    c,_,_,h,*_=setup
    r=c.put(SET,headers=h,json=CFG|opts); assert r.status_code==200,r.text
    return r.json()

def counters(setup,day=0,month=0,dt=None):
    _,app,aid,*_=setup;dt=dt or datetime.now(timezone.utc)
    with app.state.session.begin() as s:
        for key,val in [(aid+':day:'+dt.strftime('%Y%m%d'),day),(aid+':month:'+dt.strftime('%Y%m'),month)]:
            s.merge(Counter(id=key,value=val))

def records(setup,**params):
    c,_,_,h,*_=setup
    r=c.get(URL,headers=h,params=params);assert r.status_code==200
    return r.json()['records']

def test_defaults(setup):
    c,_,_,h,*_=setup
    assert c.get(SET,headers=h).json()=={'enabled':False,'daily_threshold':80,'monthly_threshold':80}
    counters(setup,20000,200000);assert records(setup)==[]

def test_exact_threshold(setup):
    counters(setup,10000,99999);configure(setup)
    r=records(setup);assert len(r)==1 and r[0]['window']=='day' and r[0]['accounted_tokens']==10000
    assert r[0]['token_limit']==20000 and r[0]['threshold']==50

def test_below(setup):
    counters(setup,9999,99999);configure(setup);assert records(setup)==[]

def test_both(setup):
    counters(setup,10000,100000);configure(setup);assert {r['window'] for r in records(setup)}=={'day','month'}
    configure(setup,daily_threshold=10,monthly_threshold=10);assert len(records(setup))==2

def test_disabled(setup):
    counters(setup,20000,200000);configure(setup,enabled=False);assert records(setup)==[]

@pytest.mark.parametrize('changes',[{'daily_threshold':0},{'daily_threshold':101},{'monthly_threshold':True},{'enabled':'true'},{'daily_threshold':1.5},{'daily_tokens':999999}])
def test_invalid(setup,changes):
    c,_,_,h,*_=setup;assert c.put(SET,headers=h,json=CFG|changes).status_code==422

def test_auth(setup):
    c,*_=setup
    assert c.get(URL).status_code==401 and c.get(SET,headers=ADMIN).status_code==401
    assert c.put(SET,json=CFG).status_code==401

def test_isolation_and_read(setup):
    c,_,_,h,_,oh=setup;counters(setup,10000);configure(setup)
    n=records(setup)[0];path=URL+'/'+n['id']+'/read'
    assert c.get(URL,headers=oh).json()['records']==[]
    assert c.get(SET,headers=oh).json()['enabled'] is False
    assert c.patch(path,headers=oh).status_code==404
    assert c.patch(path,headers=h).json()['read'] is True
    assert c.patch(path,headers=h).json()['read'] is True
    assert records(setup,unread_only=True)==[] and len(records(setup))==1

def test_rollover(setup):
    _,app,aid,*_=setup;configure(setup)
    for dt in (datetime(2025,1,31,tzinfo=timezone.utc),datetime(2025,2,1,tzinfo=timezone.utc)):
        counters(setup,10000,100000,dt)
        with app.state.session.begin() as s: bn.evaluate(s,aid,dt)
    assert {r['window_key'] for r in records(setup)}=={'20250131','202501','20250201','202502'}

def test_concurrent_dedup(setup):
    _,app,aid,*_=setup;configure(setup);counters(setup,10000,100000)
    def evaluate(_):
        with app.state.session.begin() as s: bn.evaluate(s,aid)
    with ThreadPoolExecutor(max_workers=2) as pool: list(pool.map(evaluate,range(2)))
    assert len(records(setup))==2

def test_reservation_warning(setup):
    c,_,aid,h,*_=setup
    c.patch('/admin/apps/'+aid,headers=ADMIN,json={'daily_tokens':100,'monthly_tokens':1000})
    configure(setup,daily_threshold=50)
    r=c.post('/v1/chat/completions',headers=h,json={'model':'demo-primary','messages':[{'role':'user','content':'test'}],'max_tokens':64})
    assert r.status_code==200,r.text
    n=records(setup)[0];assert n['accounted_tokens']>=50 and n['window']=='day'
    assert c.get('/v1/telemetry',headers=h).json()['quota_snapshot']['day']['accounted_tokens']==n['accounted_tokens']

def test_rejected_reservation(setup):
    c,_,aid,h,*_=setup
    c.patch('/admin/apps/'+aid,headers=ADMIN,json={'daily_tokens':1000,'monthly_tokens':1})
    configure(setup,daily_threshold=1)
    r=c.post('/v1/chat/completions',headers=h,json={'model':'demo-primary','messages':[{'role':'user','content':'test'}],'max_tokens':64})
    assert r.status_code==429 and records(setup)==[]
    assert c.get('/v1/telemetry',headers=h).json()['quota_snapshot']['day']['accounted_tokens']==0

def test_admin_limit_change(setup):
    c,_,aid,*_=setup;counters(setup,100);configure(setup)
    assert c.patch('/admin/apps/'+aid,headers=ADMIN,json={'daily_tokens':200}).status_code==200
    assert records(setup)[0]['token_limit']==200

def test_migration(tmp_path,monkeypatch):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine
    url='sqlite:///'+str(tmp_path/'old.db');monkeypatch.setenv('DATABASE_URL',url)
    cfg=Config('alembic.ini');command.upgrade(cfg,'0004_observability');eng=create_engine(url)
    with eng.begin() as s:
        s.execute(text('DROP TABLE budget_notifications'));s.execute(text('DROP TABLE budget_settings'))
        s.execute(text("INSERT INTO counters(id,value) VALUES ('sentinel',42)"))
    command.upgrade(cfg,'head');command.upgrade(cfg,'head')
    with eng.connect() as s:
        assert s.scalar(text('SELECT version_num FROM alembic_version'))=='0006_scheduled_reports'
        assert s.scalar(text("SELECT value FROM counters WHERE id='sentinel'"))==42
        assert inspect(s).has_table('budget_settings') and inspect(s).has_table('budget_notifications')
    eng.dispose()
