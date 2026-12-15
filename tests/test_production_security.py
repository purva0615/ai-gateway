"""Synthetic configuration checks, never connect to external services."""
import json
import os
import sys
import types
from unittest.mock import Mock, AsyncMock

import pytest
from fastapi.testclient import TestClient
from gateway import config, db, main
from gateway.production_security import (ConfigurationError, environment, validate_production,
    database_transport, redis_transport, production_port)
from scripts import start

DATABASE = 'postgresql://user:fixture@db.example.invalid/db?sslmode=verify-full&sslrootcert=system&gssencmode=disable'
REDIS = 'rediss://default:fixture@redis.example.invalid:6379/0'
ADMIN = 'synthetic-production-admin-fixture-0123456789'
MODELS = [{'alias':'groq-fast','provider':'groq','model':'openai/gpt-oss-20b',
           'tier':'cheap','free_confirmed':True,'tools':True,'json_output':True},
          {'alias':'gemini-balanced','provider':'gemini','model':'gemini-3.5-flash-lite',
           'tier':'balanced','free_confirmed':True,'tools':True,'json_output':True}]


def configure_production(monkeypatch, admin=ADMIN):
    for key in ('PGSERVICE','PGSERVICEFILE','PGHOSTADDR','ENABLE_DEMO','AUTO_CREATE_SCHEMA',
                'ABUSE_DISTRIBUTED','SIMULATE_GROQ_FAILURE','DATABASE_PREFER_IPV4','PORT',
                'PGVECTOR_ENABLED','RECONCILE_APP_TOKENS','EMBEDDING_MODEL','EMBEDDING_RPM',
                'EMBEDDING_DAILY_REQUEST_LIMIT','EMBEDDING_DAILY_TOKEN_LIMIT','EMBEDDING_MAX_INPUT_CHARS'):
        monkeypatch.delenv(key, raising=False)
    values = dict(APP_ENV='production', ADMIN_TOKEN=admin, DATABASE_URL=DATABASE, REDIS_URL=REDIS,
        MODELS_JSON=json.dumps(MODELS), GROQ_API_KEY='fixture-key', GEMINI_API_KEY='fixture-key',
        GROQ_FREE_TIER_CONFIRMED='1', GEMINI_FREE_TIER_CONFIRMED='1', GROQ_RPM='5',
        GEMINI_RPM='3', GROQ_DAILY_REQUEST_LIMIT='20', GEMINI_DAILY_REQUEST_LIMIT='10',
        GROQ_DAILY_TOKEN_LIMIT='20000', GEMINI_DAILY_TOKEN_LIMIT='10000',
        REPORT_SCHEDULER_ENABLED='0', SEMANTIC_CACHE='0', SEMANTIC_CACHE_REUSE='0',
        EMBEDDING_FREE_CONFIRMED='0')
    for key,value in values.items(): monkeypatch.setenv(key,value)


def fake_redis(monkeypatch, redis=None):
    if redis is None:
        redis = types.SimpleNamespace(ping=AsyncMock(return_value=True), aclose=AsyncMock())
    package=types.ModuleType('redis'); package.__path__=[]
    sub=types.ModuleType('redis.asyncio'); sub.from_url=Mock(return_value=redis); package.asyncio=sub
    monkeypatch.setitem(sys.modules,'redis',package)
    monkeypatch.setitem(sys.modules,'redis.asyncio',sub)
    return sub.from_url, redis


def mock_database(monkeypatch,tmp_path):
    # SQLite is created in development; only the connection boundary is mocked.
    with monkeypatch.context() as m:
        m.setenv('APP_ENV','development')
        engine,session=db.connect('sqlite:///'+str(tmp_path/'production-fixture.db'))
    db.Base.metadata.create_all(engine)
    monkeypatch.setattr(main,'connect',Mock(return_value=(engine,session)))
    return engine,session


@pytest.fixture(autouse=True)
def production_settings(monkeypatch):
    configure_production(monkeypatch)


def test_valid_production_config():
    registry=validate_production(config.Model)
    assert list(registry)==['groq-fast','gemini-balanced']
    assert config.models()==registry and config.admin_secret()==ADMIN


@pytest.mark.parametrize('name,value', [
    ('APP_ENV','prod'), ('APP_ENV',''), ('ADMIN_TOKEN',None), ('ADMIN_TOKEN','short'),
    ('ADMIN_TOKEN','x'*32+' '), ('ADMIN_TOKEN','x'*32+'é'), ('ADMIN_TOKEN','x'*513),
    ('DATABASE_URL',None), ('DATABASE_URL','sqlite:///fixture.db'), ('REDIS_URL',None),
    ('ENABLE_DEMO','1'), ('SIMULATE_GROQ_FAILURE','1'), ('AUTO_CREATE_SCHEMA','1'),
    ('ABUSE_DISTRIBUTED','0'), ('ABUSE_DISTRIBUTED','bad'), ('REPORT_SCHEDULER_ENABLED','yes'),
    ('DATABASE_PREFER_IPV4','yes'), ('PGVECTOR_ENABLED','yes'), ('RECONCILE_APP_TOKENS','yes'),
    ('SEMANTIC_CACHE','yes'), ('SEMANTIC_CACHE_REUSE','1'), ('GROQ_API_KEY',None),
    ('GEMINI_API_KEY',' '), ('GROQ_FREE_TIER_CONFIRMED',None), ('GEMINI_FREE_TIER_CONFIRMED','0'),
    ('GROQ_RPM',None), ('GEMINI_RPM','0'), ('GROQ_DAILY_REQUEST_LIMIT','-1'),
    ('GEMINI_DAILY_REQUEST_LIMIT','1.5'), ('GROQ_DAILY_TOKEN_LIMIT','2000000001'),
    ('GEMINI_DAILY_TOKEN_LIMIT',None), ('GROQ_RPM','6'), ('GEMINI_RPM','4'),
    ('GROQ_DAILY_REQUEST_LIMIT','21'), ('GEMINI_DAILY_REQUEST_LIMIT','11'),
    ('GROQ_DAILY_TOKEN_LIMIT','20001'), ('GEMINI_DAILY_TOKEN_LIMIT','10001'),
    ('MODELS_JSON','[]'), ('MODELS_JSON','DO_NOT_ECHO'),
    ('MODELS_JSON','{"private":"DO_NOT_ECHO"}'), ('PGHOSTADDR','192.0.2.1'),
    ('PGSERVICE','private-service'), ('PGSERVICEFILE','private-file'),
])
def test_reject_config_before_connection(monkeypatch,name,value):
    if value is None: monkeypatch.delenv(name,raising=False)
    else: monkeypatch.setenv(name,value)
    connect=Mock(side_effect=AssertionError('connection must not be attempted'))
    monkeypatch.setattr(main,'connect',connect)
    with pytest.raises(ConfigurationError) as exc: main.create_app()
    assert 'DO_NOT_ECHO' not in str(exc.value) and 'private-service' not in str(exc.value)
    connect.assert_not_called()


@pytest.mark.parametrize('url', [
    DATABASE.replace('verify-full','require'), DATABASE.replace('verify-full','verify-ca'),
    DATABASE.replace('verify-full','disable'), DATABASE.replace('sslrootcert=system','sslrootcert=/tmp/other'),
    DATABASE.replace('&sslrootcert=system',''), DATABASE.replace('&gssencmode=disable',''),
    DATABASE+'&sslmode=disable', DATABASE+'&host=other.invalid', DATABASE+'&hostaddr=192.0.2.1',
    DATABASE+'&service=custom', DATABASE+'&options=-csearch_path=public',
    DATABASE.replace('db.example.invalid','one.invalid,two.invalid'),
    DATABASE.replace('postgresql://','postgresql+psycopg2://'),
    DATABASE.replace('user:fixture@',''), DATABASE.replace('fixture@','@'),
])
def test_database_tls_rejection(url):
    with pytest.raises(ConfigurationError) as exc: database_transport(url)
    assert 'fixture@' not in str(exc.value)


@pytest.mark.parametrize('url', [
    REDIS.replace('rediss:','redis:'), REDIS+'?ssl_cert_reqs=none', REDIS+'?ssl_check_hostname=False',
    REDIS+'?connection_class=other', REDIS.replace('/0','/2'), REDIS.replace('default:fixture@',''),
    REDIS+'#fragment', REDIS.replace(':6379',':70000'),
])
def test_redis_tls_rejection(url):
    with pytest.raises(ConfigurationError) as exc: redis_transport(url)
    assert 'fixture@' not in str(exc.value)


@pytest.mark.parametrize('change', [
    {'provider':'openai','model':'gpt-4'}, {'provider':'ollama','model':'local'},
    {'provider':'demo','model':'demo-primary'}, {'model':'unapproved-model'},
    {'free_confirmed':False}, {'free_confirmed':'true'}, {'free_confirmed':1},
    {'alias':'auto'}, {'alias':'demo-pretend'}, {'alias':'gemini-balanced'},
    {'input_price':0.01}, {'output_price':-1}, {'input_price':False},
    {'context':True}, {'context':'8192'}, {'context':1}, {'tools':'true'},
    {'json_output':1}, {'unexpected_private_key':'DO_NOT_ECHO'},
])
def test_reject_unapproved_model(monkeypatch,change):
    monkeypatch.setenv('MODELS_JSON',json.dumps([{**MODELS[0],**change},MODELS[1]]))
    with pytest.raises(ConfigurationError) as exc: validate_production(config.Model)
    assert 'DO_NOT_ECHO' not in str(exc.value)


def enable_embeddings(monkeypatch):
    for k,v in dict(SEMANTIC_CACHE='1',SEMANTIC_CACHE_REUSE='1',EMBEDDING_FREE_CONFIRMED='1',
        EMBEDDING_MODEL='gemini-embedding-001',EMBEDDING_RPM='2',EMBEDDING_DAILY_REQUEST_LIMIT='20',
        EMBEDDING_DAILY_TOKEN_LIMIT='5000',EMBEDDING_MAX_INPUT_CHARS='4000').items(): monkeypatch.setenv(k,v)


@pytest.mark.parametrize('name,value', [('EMBEDDING_MODEL','other'),('EMBEDDING_FREE_CONFIRMED','0'),
    ('EMBEDDING_RPM',None),('EMBEDDING_DAILY_REQUEST_LIMIT',None),('EMBEDDING_DAILY_TOKEN_LIMIT','0'),
    ('EMBEDDING_MAX_INPUT_CHARS','bad'),('GEMINI_FREE_TIER_CONFIRMED','0'),
    ('EMBEDDING_RPM','3'), ('EMBEDDING_DAILY_REQUEST_LIMIT','21'),
    ('EMBEDDING_DAILY_TOKEN_LIMIT','5001'), ('EMBEDDING_MAX_INPUT_CHARS','4001')])
def test_embeddings_require_explicit_policy(monkeypatch,name,value):
    enable_embeddings(monkeypatch)
    assert validate_production(config.Model)
    if value is None: monkeypatch.delenv(name,raising=False)
    else: monkeypatch.setenv(name,value)
    with pytest.raises(ConfigurationError): validate_production(config.Model)


def test_disabled_semantic_reuse_does_not_require_embedding_limits(monkeypatch):
    monkeypatch.setenv('SEMANTIC_CACHE','1')
    assert validate_production(config.Model)


def test_production_db_guard_outside_application(monkeypatch):
    create=Mock(side_effect=AssertionError('must not construct insecure engine'))
    monkeypatch.setattr(db,'create_engine',create)
    with pytest.raises(ConfigurationError): db.connect('sqlite:///private.db')
    create.assert_not_called()
    engine=Mock(); engine.dialect.name='postgresql'; engine.dialect.driver='psycopg'
    create.side_effect=None; create.return_value=engine
    db.connect(DATABASE)
    assert create.call_args.args[0].startswith('postgresql+psycopg://')
    assert 'sslmode=verify-full' in create.call_args.args[0]
    assert create.call_args.kwargs['connect_args']=={'connect_timeout':10}


def test_programmatic_prod_overrides_rejected(monkeypatch):
    connect=Mock(); monkeypatch.setattr(main,'connect',connect)
    for kwargs in ({'registry':{}},{'provider_override':{}}):
        with pytest.raises(ConfigurationError): main.create_app(**kwargs)
    connect.assert_not_called()


def test_production_lifespan_verified_tls_and_no_proxy(monkeypatch,tmp_path):
    mock_database(monkeypatch,tmp_path)
    factory,redis=fake_redis(monkeypatch)
    original=main.httpx.AsyncClient
    http_factory=Mock(side_effect=original)
    monkeypatch.setattr(main.httpx,'AsyncClient',http_factory)
    app=main.create_app()
    with TestClient(app) as client:
        assert client.get('/ready').status_code==200
        assert client.get('/health').json()=={'status':'ok','mode':'configured','models':2,'docs_enabled':False}
        assert set(app.state.adapters)=={'groq','gemini'}
        assert factory.call_args.kwargs['ssl_cert_reqs']=='required'
        assert factory.call_args.kwargs['ssl_check_hostname'] is True
        assert http_factory.call_args.kwargs['trust_env'] is False
        assert http_factory.call_args.kwargs['verify'] is True
        assert http_factory.call_args.kwargs['follow_redirects'] is False
    redis.ping.assert_awaited_once(); redis.aclose.assert_awaited_once()


@pytest.mark.parametrize('failure',[False, RuntimeError('PRIVATE_REDIS_VALUE')])
def test_production_startup_redis_failure_sanitized(monkeypatch,tmp_path,failure):
    mock_database(monkeypatch,tmp_path)
    _,redis=fake_redis(monkeypatch)
    if isinstance(failure,Exception): redis.ping.side_effect=failure
    else: redis.ping.return_value=failure
    with pytest.raises(RuntimeError,match='Production resource initialization') as exc:
        with TestClient(main.create_app()): pass
    assert 'PRIVATE_REDIS_VALUE' not in str(exc.value)
    redis.aclose.assert_awaited_once()


@pytest.mark.parametrize('port',['0','65536','abc','+8000','8000 '])
def test_invalid_production_port(monkeypatch,port):
    monkeypatch.setenv('PORT',port)
    with pytest.raises(ConfigurationError): production_port()


def test_launcher_preflight_before_migration(monkeypatch,capsys):
    migrate=Mock(); launch=Mock(); load=Mock()
    monkeypatch.setattr(start,'migrate',migrate); monkeypatch.setattr(start.os,'execv',launch)
    monkeypatch.setattr(start,'load_environment',load)
    monkeypatch.setenv('REDIS_URL','redis://PRIVATE_REDIS_VALUE@redis.example.invalid')
    assert start.main(production=True)==1
    migrate.assert_not_called(); launch.assert_not_called(); load.assert_not_called()
    assert 'PRIVATE_REDIS_VALUE' not in capsys.readouterr().out


def test_launcher_explicit_production_mode(monkeypatch):
    migrate=Mock(); monkeypatch.setattr(start,'migrate',migrate)
    monkeypatch.setenv('APP_ENV','development')
    assert start.main(production=True)==1
    monkeypatch.setenv('APP_ENV','production')
    assert start.main()==1
    migrate.assert_not_called()


def test_launcher_production_uses_injected_environment(monkeypatch):
    migrate=Mock(return_value=True); launch=Mock(); load=Mock()
    monkeypatch.setattr(start,'migrate',migrate); monkeypatch.setattr(start.os,'execv',launch)
    monkeypatch.setattr(start,'load_environment',load); monkeypatch.setenv('PORT','9000')
    assert start.main(production=True)==0
    migrate.assert_called_once(); load.assert_not_called(); launch.assert_called_once()
    assert launch.call_args.args[1][-7:]==['gateway.main:app','--host','0.0.0.0','--port','9000','--no-access-log','--no-proxy-headers']
    assert os.environ['AUTO_CREATE_SCHEMA']=='0'


def test_development_keeps_local_demo(monkeypatch):
    monkeypatch.setenv('APP_ENV','development'); monkeypatch.setenv('MODELS_JSON','[]')
    assert set(config.models())=={'demo-primary','demo-backup'}
    assert environment()=='development'


def test_lower_reviewed_budgets_are_allowed(monkeypatch):
    monkeypatch.setenv('GROQ_RPM','1')
    monkeypatch.setenv('GEMINI_DAILY_REQUEST_LIMIT','1')
    monkeypatch.setenv('GROQ_DAILY_TOKEN_LIMIT','1000')
    assert validate_production(config.Model)
