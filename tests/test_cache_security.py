"""Security regression tests: no cloud calls; mocked vectors and local SQLite."""
import json
import time
from types import SimpleNamespace
from dataclasses import replace
import pytest
from sqlalchemy import text, select
from gateway import cache_security as cs
from gateway.config import Model
from gateway.db import Base, Application, Cache, Counter, connect
from scripts.cleanup import maintenance
from test_embedding_quota import env, setup


def test_equal_vectors_not_equivalent(setup):
    make,send,counts,calls,_=setup; h=make()
    assert not send(h,'allow access')['gateway']['cache_hit']
    assert not send(h,'deny access')['gateway']['cache_hit']
    assert calls==['allow access','deny access']


def test_semantic_cross_application_denied(setup):
    make,send,_,calls,_=setup; a=make(); b=make()
    send(a,'hello')
    assert not send(b,'hello ')['gateway']['cache_hit']
    assert len(calls)==2


def test_semantic_opt_in_required(setup):
    make,send,counts,calls,_=setup; h=make(); h.pop('X-Cache-Semantic')
    send(h,'hello'); assert send(h,'hello')['gateway']['cache_hit']
    assert not send(h,'hello ')['gateway']['cache_hit']
    assert calls==[] and counts()==(0,0,0)


def test_semantic_disabled_server(setup,monkeypatch):
    monkeypatch.setenv('SEMANTIC_CACHE_REUSE','0')
    make,send,_,calls,_=setup; h=make(); send(h,'hello')
    assert not send(h,'hello ')['gateway']['cache_hit'] and calls==[]


def test_prompt_version_isolation(setup):
    make,send,_,_,_=setup; h=make(); h['X-Prompt-Version']='v1'; send(h,'hello')
    h['X-Prompt-Version']='v2'; assert not send(h,'hello')['gateway']['cache_hit']


def test_private_request_never_reads_public_hit(setup):
    make,send,_,calls,_=setup; h=make(); send(h,'hello'); h.pop('X-Cache-Public')
    assert not send(h,'hello')['gateway']['cache_hit'] and calls==['hello']


@pytest.mark.parametrize('content',['price 10','price 100','a\nb','éé','hello!','x  y',''])
def test_unsafe_semantic_inputs(content):
    assert cs.semantic_guard(content) is None


def test_case_and_negation_guard():
    assert cs.semantic_guard('hello') != cs.semantic_guard('Hello')
    assert cs.semantic_guard('allow access') != cs.semantic_guard('do not allow access')
    assert cs.semantic_guard('hello ') == cs.semantic_guard('hello')


def payload():
    return {'model':'auto','messages':[{'role':'user','content':'hello'}],'max_tokens':256,'temperature':0.2,'stream':False}


@pytest.mark.parametrize('extra',[{'tools':[]},{'tool_choice':'none'},{'response_format':{}},{'stream':True},{'messages':[{'role':'user','content':'hello','reasoning':'hidden'}]},{'messages':[{'role':'user','content':None}]},{'messages':[{'role':'system','content':'hello'}]}])
def test_cache_eligibility_rejects_non_plain_text(extra):
    assert not cs.eligible(SimpleNamespace(cache=True),{**payload(),**extra},{'x-cache-public':'true'})


def test_cache_identity_changes_with_model_epoch_and_payload(monkeypatch):
    m=Model('a','demo','one'); p=payload(); h={}; base=cs.identity('app',p,[m],h)
    assert base!=cs.identity('app',p,[replace(m,model='two')],h)
    assert base!=cs.identity('app',{**p,'max_tokens':512},[m],h)
    assert base!=cs.identity('other',p,[m],h)
    monkeypatch.setenv('CACHE_EPOCH','another'); assert base!=cs.identity('app',p,[m],h)


def answer():
    return {'id':'id','model':'a','choices':[{'finish_reason':'stop','message':{'role':'assistant','content':'ok','reasoning':'not cached'}}]}


@pytest.mark.parametrize('finish',['length','tool_calls','content_filter',None])
def test_incomplete_responses_not_cached(finish):
    d=answer(); d['choices'][0]['finish_reason']=finish
    assert cs.pack(d,'a',None) is None


def test_cached_response_projection_and_owner_check():
    packed=cs.pack(answer(),'a','guard'); entry=SimpleNamespace(id='id',app_id='app',scope='scope',expires=100,response=packed)
    result=cs.unpack(entry,'app','scope','a',0,guard='guard',exact_id='id')
    assert result['choices'][0]['message']=={'role':'assistant','content':'ok'}
    for args in [('other','scope','a',0),('app','other','a',0),('app','scope','b',0),('app','scope','a',100)]:
        assert cs.unpack(entry,*args) is None
    assert cs.unpack(entry,'app','scope','a',0,guard='other') is None
    assert cs.unpack(entry,'app','scope','a',0,exact_id='other') is None
    entry.response='not json'; assert cs.unpack(entry,'app','scope','a',0) is None
    entry.response=json.dumps(answer()); assert cs.unpack(entry,'app','scope','a',0) is None


def test_invalid_vectors_fail_closed():
    a=[1.0]+[0.0]*767
    assert cs.similarity(a,json.dumps(a))==1
    for b in ([True]*768,[float('nan')]*768,[0.0]*768,[1.0],['x']*768):
        assert cs.similarity(a,json.dumps(b))==0


def test_cleanup_preview_and_apply(tmp_path):
    eng,S=connect('sqlite:///'+str(tmp_path/'cleanup.db')); Base.metadata.create_all(eng)
    with S.begin() as s:
        s.add(Application(id='a',name='a')); s.flush()
        s.add_all([Cache(id='expired',app_id='a',scope='s',response='{}',expires=1),Cache(id='active',app_id='a',scope='s',response='{}',expires=2e9),Counter(id='a:day:20200101',value=1),Counter(id='a:month:202001',value=1),Counter(id='embedding:gemini:req:20200101',value=1),Counter(id='a:day:invalid',value=1)])
        s.execute(text('CREATE TABLE cache_vectors (id TEXT PRIMARY KEY)'))
        s.execute(text("INSERT INTO cache_vectors VALUES ('expired'),('active'),('orphan')"))
    with S.begin() as s:
        assert maintenance(s,now=1.8e9)=={'expired_cache_entries':1,'expired_or_orphan_vectors':2,'old_fixed_window_counters':2}
        assert len(s.scalars(select(Cache)).all())==2
    with S.begin() as s:
        maintenance(s,apply=True,now=1.8e9)
        assert s.scalars(select(Cache.id)).all()==['active']
        assert s.execute(text('SELECT id FROM cache_vectors')).scalars().all()==['active']
        assert set(s.scalars(select(Counter.id)).all())=={'a:month:202001','a:day:invalid'}
    eng.dispose()
