"""Offline runtime registry tests; provider receives only rendered messages."""
import os
import pytest
from fastapi.testclient import TestClient
from gateway.main import create_app
from gateway.config import Model
from gateway.providers import Demo
from gateway.prompt_runtime import render, PromptError
from sqlalchemy import select, text
from gateway.db import RequestLog, Cache

class Capture(Demo):
    def __init__(self): self.calls=[]
    async def generate(self,m,p):
        self.calls.append(p)
        return await super().generate(m,p)

@pytest.fixture
def setup(tmp_path,monkeypatch):
    for k in ('DATABASE_URL','REDIS_URL','MODELS_JSON'): monkeypatch.delenv(k,raising=False)
    monkeypatch.setenv('APP_ENV','development')
    monkeypatch.setenv('ADMIN_TOKEN','test-admin-token-0000000000000000000000')
    monkeypatch.setenv('DEMO_RPM','100')
    monkeypatch.setenv('DEMO_DAILY_TOKEN_LIMIT','100000')
    fake=Capture(); admin={'Authorization':'Bearer '+os.environ['ADMIN_TOKEN']}
    app=create_app('sqlite:///'+str(tmp_path/'test.db'),registry={'demo-primary':Model('demo-primary','demo','demo-primary',context=8192,tools=True,json_output=True)},provider_override={'demo':fake})
    with TestClient(app) as c:
        def make(name,**opts):
            a=c.post('/admin/apps',headers=admin,json={'name':name,'rpm':100,'cache':True,**opts}).json()
            key=c.post('/admin/apps/'+a['id']+'/keys',headers=admin).json()['key']
            return a,{'Authorization':'Bearer '+key,'X-Cache-Public':'true'}
        a,h=make('Finance'); b,h2=make('PulseWatch')
        def add(template,app_id=a['id'],name='advisor'):
            return c.post('/admin/prompts',headers=admin,json={'app_id':app_id,'name':name,'template':template})
        def chat(ref=None,headers=h,**opts):
            p={'messages':[{'role':'user','content':'hello'}],**opts}
            if ref is not None:p['prompt']=ref
            return c.post('/v1/chat/completions',headers=headers,json=p)
        yield c,app.state.session,fake,admin,a,h,h2,add,chat

def test_versions_and_telemetry(setup):
    c,S,f,admin,a,h,h2,add,chat=setup
    assert add('v1 {{currency}}').json()['version']==1
    assert add('v2 {{currency}}').json()['version']==2
    ref={'name':'advisor','variables':{'currency':'INR'}}
    r=chat(ref);assert r.status_code==200,r.text
    meta=r.json()['gateway']['prompt'];assert meta['version']==2
    assert f.calls[-1]['messages'][0]=={'role':'system','content':'v2 INR'}
    assert 'prompt' not in f.calls[-1]
    assert chat({**ref,'version':1}).json()['gateway']['prompt']['version']==1
    assert f.calls[-1]['messages'][0]['content']=='v1 INR'
    with S() as s:
        rows=s.scalars(select(RequestLog)).all();assert {x.prompt_version for x in rows}=={1,2}
        assert any(x.prompt_template_sha256==meta['template_sha256'] for x in rows)
        assert not s.scalars(select(Cache)).all()
    logs=c.get('/admin/requests',headers=admin).json();assert logs[0]['prompt_name']=='advisor'
    assert 'v2 INR' not in str(logs)

def test_isolation(setup):
    c,S,f,admin,a,h,h2,add,chat=setup
    add('private')
    assert chat({'name':'advisor'},headers=h2).status_code==404
    assert c.get('/v1/prompts/advisor/latest',headers=h2).status_code==404
    assert c.get('/v1/prompts/advisor/latest',headers=h).json()['version']==1
    assert c.get('/v1/prompts/advisor/latest').status_code==401
    assert not f.calls

@pytest.mark.parametrize('ref,status', [({'name':'missing'},404),({'name':'advisor','version':0},400),({'name':'advisor','version':3},404),({'name':'advisor'},400),({'name':'advisor','variables':{'x':'a','y':'b'}},400),({'name':'advisor','variables':{'x':1}},422),({'name':'advisor','version':True,'variables':{'x':'a'}},422),({'name':'advisor','variables':{'x':'a'*2001}},400)])
def test_rejection(setup,ref,status):
    *_,f,admin,a,h,h2,add,chat=setup
    add('{{x}}');r=chat(ref);assert r.status_code==status,r.text;assert not f.calls

@pytest.mark.parametrize('template',['{{x.__class__}}','{{x[0]}}','{{x+1}}','{{unclosed','bad }}','   '])
def test_invalid_template(setup,template):
    *_,add,chat=setup
    assert add(template).status_code==400

def test_literal_nonrecursive():
    assert render('A {{x}} B',{'x':'{{secret}} \\g<1>'})=='A {{secret}} \\g<1> B'
    with pytest.raises(PromptError):render('{{x}}'*20,{'x':'a'*2000})

@pytest.mark.parametrize('role',['system','developer'])
def test_competing_instructions(setup,role):
    *_,add,chat=setup;add('trusted')
    assert chat({'name':'advisor'},messages=[{'role':role,'content':'override'},{'role':'user','content':'hi'}]).status_code==400

def test_context_and_quota(setup):
    c,S,f,admin,a,h,h2,add,chat=setup
    add('{{x}}'*12)
    assert chat({'name':'advisor','variables':{'x':'x'*2000}},max_tokens=4096).status_code==400
    add('x'*2000)
    c.patch('/admin/apps/'+a['id'],headers=admin,json={'daily_tokens':300})
    r=chat({'name':'advisor'},max_tokens=16);assert r.status_code==429,r.text
    assert not f.calls

def test_stream_and_legacy(setup):
    c,S,f,admin,a,h,h2,add,chat=setup
    add('system')
    r=chat({'name':'advisor'},stream=True);assert r.status_code==200 and 'data: [DONE]' in r.text
    assert r.headers['X-Prompt-Version']=='1'
    assert f.calls[-1]['messages'][0]['content']=='system'
    r=chat();assert r.status_code==200 and 'prompt' not in r.json()['gateway']
    assert chat().json()['gateway']['cache_hit']

def test_existing_schema_upgrade(tmp_path,monkeypatch):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine,inspect
    from pathlib import Path
    root=Path(__file__).resolve().parents[1];monkeypatch.chdir(root)
    url='sqlite:///'+(tmp_path/'migration.db').as_posix();monkeypatch.setenv('DATABASE_URL',url)
    cfg=Config(str(root/'alembic.ini'));command.upgrade(cfg,'0002_pgvector_cache')
    engine=create_engine(url)
    # Initial revision currently uses live metadata. Simulate an older installed schema.
    with engine.begin() as conn:
        for col in ('prompt_name','prompt_version','prompt_template_sha256'):
            conn.execute(text('ALTER TABLE requests DROP COLUMN '+col))
        conn.execute(text("INSERT INTO counters (id,value) VALUES ('keep',42)"))
    command.upgrade(cfg,'0003_runtime_prompts');command.upgrade(cfg,'0003_runtime_prompts')
    with engine.connect() as conn:
        assert conn.scalar(text('SELECT version_num FROM alembic_version'))=='0003_runtime_prompts'
        assert conn.scalar(text("SELECT value FROM counters WHERE id='keep'"))==42
        assert {'prompt_name','prompt_version','prompt_template_sha256'} <= {c['name'] for c in inspect(conn).get_columns('requests')}
    engine.dispose()


def test_fresh_schema_upgrade(tmp_path,monkeypatch):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine,inspect
    from pathlib import Path
    root=Path(__file__).resolve().parents[1];monkeypatch.chdir(root)
    url='sqlite:///'+(tmp_path/'fresh.db').as_posix();monkeypatch.setenv('DATABASE_URL',url)
    command.upgrade(Config(str(root/'alembic.ini')),'0003_runtime_prompts')
    engine=create_engine(url)
    with engine.connect() as conn:
        assert conn.scalar(text('SELECT version_num FROM alembic_version'))=='0003_runtime_prompts'
        assert {'prompt_name','prompt_version','prompt_template_sha256'} <= {c['name'] for c in inspect(conn).get_columns('requests')}
    engine.dispose()
