import socket
from unittest.mock import Mock
import pytest
from sqlalchemy import text
from gateway import db

@pytest.fixture(autouse=True)
def clean_pg_env(monkeypatch):
    for key in ('PGHOSTADDR','PGSERVICE','PGPORT','DATABASE_PREFER_IPV4'):
        monkeypatch.delenv(key, raising=False)


def records(*ips):
    return [(socket.AF_INET,socket.SOCK_STREAM,6,'',(ip,5432)) for ip in ips]


def test_dynamic_resolution_and_native_failover_parameters(monkeypatch):
    lookup=Mock(side_effect=[records('192.0.2.1','192.0.2.2','192.0.2.1'),records('192.0.2.3')])
    monkeypatch.setattr(db.socket,'getaddrinfo',lookup)
    dialect=Mock()
    params=dict(host='db.example.invalid',port=5432,user='test',password='dummy',dbname='db',sslmode='verify-full',channel_binding='require',connect_timeout=10)
    original=params.copy()
    assert db._ipv4_connect(dialect,None,[],params) is dialect.connect.return_value
    assert dialect.connect.call_args.kwargs == dict(original,host='db.example.invalid,db.example.invalid',hostaddr='192.0.2.1,192.0.2.2',port='5432,5432')
    db._ipv4_connect(dialect,None,[],params)
    assert dialect.connect.call_args.kwargs == dict(original,hostaddr='192.0.2.3',port='5432')
    assert params==original
    assert lookup.call_count==2
    lookup.assert_called_with('db.example.invalid',5432,socket.AF_INET,socket.SOCK_STREAM)


@pytest.mark.parametrize('params',[{}, {'host':'/tmp'}, {'host':'a,b'}, {'host':'a','hostaddr':'192.0.2.1'}, {'host':'a','service':'custom'}, {'host':'a','port':'5432,5433'}])
def test_explicit_or_unsupported_routing_preserved(monkeypatch,params):
    lookup=Mock(); monkeypatch.setattr(db.socket,'getaddrinfo',lookup)
    dialect=Mock()
    assert db._ipv4_connect(dialect,None,[],params) is None
    lookup.assert_not_called(); dialect.connect.assert_not_called()


@pytest.mark.parametrize('key',['PGHOSTADDR','PGSERVICE'])
def test_environment_routing_preserved(monkeypatch,key):
    monkeypatch.setenv(key,'explicit')
    assert db._ipv4_connect(Mock(),None,[],{'host':'a'}) is None


@pytest.mark.parametrize('failure',[OSError('private detail'), []])
def test_dns_failure_fails_closed(monkeypatch,failure):
    lookup=Mock(side_effect=failure if isinstance(failure,Exception) else None,return_value=failure)
    monkeypatch.setattr(db.socket,'getaddrinfo',lookup)
    dialect=Mock(); dialect.dbapi.OperationalError=RuntimeError
    with pytest.raises(RuntimeError,match='IPv4') as exc:
        db._ipv4_connect(dialect,None,[],{'host':'a'})
    assert 'private detail' not in str(exc.value)
    dialect.connect.assert_not_called()


@pytest.mark.parametrize('enabled',[False,True])
def test_policy_registration(monkeypatch,enabled):
    monkeypatch.setenv('DATABASE_PREFER_IPV4',str(int(enabled)))
    eng=Mock(); eng.dialect.name='postgresql'; eng.dialect.driver='psycopg'
    monkeypatch.setattr(db,'create_engine',Mock(return_value=eng))
    listen=Mock(); monkeypatch.setattr(db.event,'listen',listen)
    db.connect('postgresql://db.example.invalid/db')
    if enabled: listen.assert_called_once_with(eng,'do_connect',db._ipv4_connect)
    else: listen.assert_not_called()


def test_sqlite_unaffected(tmp_path,monkeypatch):
    monkeypatch.setenv('DATABASE_PREFER_IPV4','1')
    lookup=Mock(); monkeypatch.setattr(db.socket,'getaddrinfo',lookup)
    eng,_=db.connect('sqlite:///'+str(tmp_path/'ipv4.db'))
    try:
        with eng.connect() as conn: assert conn.execute(text('SELECT 1')).scalar()==1
    finally: eng.dispose()
    lookup.assert_not_called()
