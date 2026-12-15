from datetime import date, datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
import asyncio
import json
import threading
import pytest
from sqlalchemy import select, text, inspect
from gateway import reports as cr
from gateway.db import ClientReport, ReportSettings, BudgetNotification, Application
from test_client_analytics import setup, seed, ADMIN

URL='/v1/reports'; SET=URL+'/settings'; GEN=URL+'/generate'
CFG={'enabled':True,'frequency':'daily','local_time':'09:00','timezone':'Asia/Kolkata'}
UTC=timezone.utc
DT=datetime(2025,1,2,3,0,tzinfo=UTC)
PARAMS={'start':'2025-01-01','end':'2025-01-03'}

@pytest.fixture(autouse=True)
def disable_live_scheduler(monkeypatch):
    monkeypatch.setenv('REPORT_SCHEDULER_ENABLED','0')

def configure(setup,dt=DT,**changes):
    _,app,aid,*_=setup
    with app.state.session.begin() as s:
        return cr.save_settings(s,aid,cr.SettingsInput(**(CFG|changes)),dt)

def history(setup):
    c,_,_,h,*_=setup
    r=c.get(URL,headers=h);assert r.status_code==200
    return r.json()['records']

def generate(setup,params=PARAMS):
    c,_,_,h,*_=setup
    r=c.post(GEN,headers=h,params=params);assert r.status_code==200,r.text
    return r.json()

def test_defaults_and_settings(setup):
    c,_,_,h,_,oh=setup
    assert not c.get(SET,headers=h).json()['enabled']
    r=c.put(SET,headers=h,json=CFG);assert r.status_code==200,r.text
    assert r.json()['enabled'] and r.json()['next_run']
    assert c.get(SET,headers=h).json()==r.json()
    assert not c.get(SET,headers=oh).json()['enabled']
    r=c.put(SET,headers=h,json=CFG|{'enabled':False})
    assert r.json()['next_run'] is None

@pytest.mark.parametrize('changes',[{'frequency':'hourly'},{'local_time':'24:00'},{'local_time':'9:00'},{'timezone':'Invalid/Zone'},{'enabled':'true'},{'daily_tokens':99}])
def test_invalid_settings(setup,changes):
    c,_,_,h,*_=setup
    assert c.put(SET,headers=h,json=CFG|changes).status_code==422

@pytest.mark.parametrize('frequency,expected',[('daily','2025-01-02T03:30:00+00:00'),('weekly','2025-01-06T03:30:00+00:00'),('fortnightly','2025-01-06T03:30:00+00:00'),('monthly','2025-02-01T03:30:00+00:00')])
def test_next_slot(frequency,expected):
    assert cr.stamp(cr.next_slot(CFG|{'frequency':frequency},DT))==expected

def test_strict_next_and_month_range():
    slot=datetime(2025,3,1,3,30,tzinfo=UTC)
    assert cr.next_slot(CFG|{'frequency':'monthly'},slot)==datetime(2025,4,1,3,30,tzinfo=UTC)
    assert cr.report_period('monthly',slot)==(date(2025,2,1),date(2025,3,1))
    assert cr.report_period('fortnightly',slot)==(date(2025,2,15),date(2025,3,1))

def test_dst():
    try: cr.zone('America/New_York')
    except ValueError: pytest.skip('IANA timezone data unavailable')
    cfg=CFG|{'timezone':'America/New_York','local_time':'02:30'}
    assert cr.next_slot(cfg,datetime(2025,3,9,0,tzinfo=UTC))==datetime(2025,3,10,6,30,tzinfo=UTC)
    cfg['local_time']='01:30'
    slot=cr.next_slot(cfg,datetime(2025,11,2,0,tzinfo=UTC))
    assert slot==datetime(2025,11,2,5,30,tzinfo=UTC)
    assert cr.next_slot(cfg,slot)==datetime(2025,11,3,6,30,tzinfo=UTC)

def test_manual_snapshot_isolation_and_delete(setup):
    c,app,aid,h,other,oh=setup
    seed(setup,day='2025-01-02',attempts=[{}]);seed(setup,aid=other,day='2025-01-02',attempts=[{}])
    with app.state.session.begin() as s:
        for target in (aid,other):
            s.add(BudgetNotification(app_id=target,window='day',window_key='20250102',threshold=50,accounted_tokens=10000,token_limit=20000,created='2025-01-02T12:00:00+00:00'))
    x=generate(setup);rid=x['id'];report=x['report']
    assert report['llm_calls']==0 and report['analytics']['app_id']==aid
    assert report['analytics']['summary']['requests']==1 and len(report['budget_warnings'])==1
    assert report['recommendations']['llm_calls']==0
    assert report['analytics']['previous_period']['summary']['requests']==0
    assert len(history(setup))==1 and 'report' not in history(setup)[0]
    seed(setup,day='2025-01-02',attempts=[{}]);assert generate(setup)==x
    assert c.get(URL+'/'+rid,headers=h).json()==x
    assert c.get(URL,headers=oh).json()['records']==[]
    assert c.get(URL+'/'+rid,headers=oh).status_code==404
    assert c.delete(URL+'/'+rid,headers=oh).status_code==404
    assert c.delete(URL+'/'+rid,headers=h).json()=={'deleted':True}
    assert history(setup)==[]
    assert generate(setup)['report']['analytics']['summary']['requests']==2

def test_auth(setup):
    c,*_=setup
    for url in (URL,SET,URL+'/missing'):
        assert c.get(url).status_code==401
    assert c.post(GEN,headers=ADMIN).status_code==401
    assert c.put(SET,json=CFG).status_code==401
    assert c.delete(URL+'/missing').status_code==401

def test_invalid_period(setup):
    c,_,_,h,*_=setup
    for params in ({'days':32},{'start':'2025-01-02'},{'start':'2025-01-03','end':'2025-01-01'}):
        assert c.post(GEN,headers=h,params=params).status_code in (400,422)

def test_history_cap(setup,monkeypatch):
    c,_,_,h,*_=setup;monkeypatch.setattr(cr,'MAX_REPORTS',1)
    x=generate(setup);assert generate(setup)==x
    assert c.post(GEN,headers=h,params={'start':'2025-01-02','end':'2025-01-03'}).status_code==400
    assert len(history(setup))==1

def test_payload_cap(setup,monkeypatch):
    c,_,_,h,*_=setup;monkeypatch.setattr(cr,'MAX_REPORT_BYTES',1)
    assert c.post(GEN,headers=h,params=PARAMS).status_code==400
    assert history(setup)==[]

def test_due_generation(setup):
    c,app,aid,h,*_=setup
    seed(setup,day='2025-01-01',attempts=[{}]);configure(setup)
    due=DT+timedelta(minutes=30)
    assert cr.run_due(app.state.session,due-timedelta(seconds=1))==0
    assert cr.run_due(app.state.session,due)==1
    assert cr.run_due(app.state.session,due)==0
    x=history(setup)[0];assert x['source']=='scheduled' and x['period_start']=='2025-01-01' and x['period_end']=='2025-01-02'
    assert c.get(URL+'/'+x['id'],headers=h).json()['report']['analytics']['summary']['requests']==1
    cfg=c.get(SET,headers=h).json();assert cfg['last_result']=='generated' and cfg['next_run']=='2025-01-03T03:30:00+00:00'

def test_missed_skip(setup):
    c,app,_,h,*_=setup;configure(setup)
    assert cr.run_due(app.state.session,DT+timedelta(minutes=35))==0
    assert history(setup)==[]
    assert c.get(SET,headers=h).json()['last_result']=='skipped'

def test_schedule_disabled_app(setup):
    c,app,aid,h,*_=setup;configure(setup)
    with app.state.session.begin() as s:s.get(Application,aid).enabled=False
    assert cr.run_due(app.state.session,DT+timedelta(minutes=30))==0
    with app.state.session() as s:assert s.get(ReportSettings,aid).last_result=='skipped'

def test_scheduled_limit(setup,monkeypatch):
    c,app,_,h,*_=setup;configure(setup);monkeypatch.setattr(cr,'MAX_REPORT_BYTES',1)
    assert cr.run_due(app.state.session,DT+timedelta(minutes=30))==0
    assert history(setup)==[] and c.get(SET,headers=h).json()['last_result']=='report_limit'

def test_concurrent_slot(setup):
    _,app,*_=setup;configure(setup);due=DT+timedelta(minutes=30)
    barrier=threading.Barrier(2)
    def run(_):
        barrier.wait(timeout=5)
        return cr.run_due(app.state.session,due)
    with ThreadPoolExecutor(max_workers=2) as pool: results=list(pool.map(run,range(2)))
    assert sum(results)==1 and len(history(setup))==1

def test_concurrent_manual(setup):
    c,_,_,h,*_=setup;barrier=threading.Barrier(2)
    def run(_):
        barrier.wait(timeout=5)
        return generate(setup)['id']
    with ThreadPoolExecutor(max_workers=2) as pool: ids=list(pool.map(run,range(2)))
    assert ids[0]==ids[1] and len(history(setup))==1

@pytest.mark.asyncio
async def test_scheduler_sleep_wake_stop(monkeypatch):
    called=threading.Event();count=[]
    def scan(_):count.append(1);called.set();return None
    monkeypatch.setattr(cr,'scan',scan)
    stop=asyncio.Event();wake=asyncio.Event();task=asyncio.create_task(cr.scheduler(None,stop,wake))
    wake.set();assert await asyncio.to_thread(called.wait,2)
    await asyncio.sleep(.05);assert len(count)==1
    called.clear();wake.set();assert await asyncio.to_thread(called.wait,2)
    stop.set();wake.set();await asyncio.wait_for(task,2);assert len(count)==2

def test_migration(tmp_path,monkeypatch):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine
    url='sqlite:///'+str(tmp_path/'old.db');monkeypatch.setenv('DATABASE_URL',url)
    cfg=Config('alembic.ini');command.upgrade(cfg,'0005_budget_notifications');eng=create_engine(url)
    with eng.begin() as s:
        s.execute(text('DROP TABLE client_reports'));s.execute(text('DROP TABLE report_settings'))
        s.execute(text("INSERT INTO counters(id,value) VALUES ('sentinel',42)"))
    command.upgrade(cfg,'head');command.upgrade(cfg,'head')
    with eng.connect() as s:
        assert s.scalar(text('SELECT version_num FROM alembic_version'))=='0006_scheduled_reports'
        assert s.scalar(text("SELECT value FROM counters WHERE id='sentinel'"))==42
        assert inspect(s).has_table('report_settings')
        assert any(set(x['column_names'])=={'app_id','dedup_key'} for x in inspect(s).get_unique_constraints('client_reports'))
    eng.dispose()

def test_live_scheduler_in_process(tmp_path,monkeypatch):
    import time as clock
    from fastapi.testclient import TestClient
    from gateway.main import create_app
    monkeypatch.setenv('REPORT_SCHEDULER_ENABLED','1')
    monkeypatch.setenv('APP_ENV','development')
    monkeypatch.setenv('ADMIN_TOKEN',ADMIN['Authorization'][7:])
    for key in ('DATABASE_URL','REDIS_URL','MODELS_JSON'):monkeypatch.delenv(key,raising=False)
    original=cr.next_slot
    calls=[]
    def next_test_slot(cfg,after):
        calls.append(1)
        if len(calls)==1:return (after+timedelta(seconds=2)).replace(microsecond=0)
        return original(cfg,after)
    monkeypatch.setattr(cr,'next_slot',next_test_slot)
    app=create_app('sqlite:///'+str(tmp_path/'timer.db'))
    with TestClient(app) as c:
        aid=c.post('/admin/apps',headers=ADMIN,json={'name':'automatic'}).json()['id']
        key=c.post('/admin/apps/'+aid+'/keys',headers=ADMIN).json()['key']
        h={'Authorization':'Bearer '+key}
        assert c.put(SET,headers=h,json=CFG).status_code==200
        deadline=clock.monotonic()+7
        while clock.monotonic()<deadline:
            records=c.get(URL,headers=h).json()['records']
            if records:break
            clock.sleep(.1)
        assert len(records)==1 and records[0]['source']=='scheduled'
        assert c.get(SET,headers=h).json()['last_result']=='generated'
