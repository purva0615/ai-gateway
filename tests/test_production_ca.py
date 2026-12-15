import pytest
from unittest.mock import Mock
from gateway import db
from gateway.production_security import database_transport, ConfigurationError

URL = 'postgresql://user:fixture@db.example.invalid/db?sslmode=verify-full&sslrootcert=certifi&gssencmode=disable'

@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv('APP_ENV','production')
    for name in ('PGSERVICE','PGSERVICEFILE','PGHOSTADDR','DATABASE_PREFER_IPV4'):
        monkeypatch.delenv(name,raising=False)

@pytest.mark.parametrize('source',['certifi','system'])
def test_allowed(source):
    url=URL.replace('certifi',source)
    assert database_transport(url)==url

@pytest.mark.parametrize('url',[URL.replace('certifi','/tmp/ca.pem'),URL.replace('verify-full','require'),URL.replace('certifi','certifi&sslrootcert=system'),URL.replace('&sslrootcert=certifi','')])
def test_rejected(url):
    with pytest.raises(ConfigurationError): database_transport(url)

@pytest.mark.parametrize('source',['certifi','system'])
def test_engine_policy(monkeypatch,source):
    engine=Mock(); engine.dialect.name='postgresql'; engine.dialect.driver='psycopg'
    create=Mock(return_value=engine); monkeypatch.setattr(db,'create_engine',create)
    db.connect(URL.replace('certifi',source))
    args=create.call_args.kwargs['connect_args']
    assert args['connect_timeout']==10
    assert 'sslmode=verify-full' in create.call_args.args[0]
    assert 'gssencmode=disable' in create.call_args.args[0]
    if source=='certifi':
        assert args['sslrootcert']==db.certifi.where()
        assert 'sslrootcert=' not in create.call_args.args[0]
    else:
        assert 'sslrootcert=system' in create.call_args.args[0]
        assert 'sslrootcert' not in args

def test_missing_bundle(monkeypatch,tmp_path):
    monkeypatch.setattr(db.certifi,'where',lambda:str(tmp_path/'missing'))
    create=Mock(); monkeypatch.setattr(db,'create_engine',create)
    with pytest.raises(ConfigurationError,match='bundle unavailable'): db.connect(URL)
    create.assert_not_called()

def test_ipv4_preserves_ca(monkeypatch):
    monkeypatch.setattr(db.socket,'getaddrinfo',lambda *a:[(0,0,0,'',('192.0.2.1',5432))])
    dialect=Mock(); params={'host':'db.example.invalid','sslmode':'verify-full','sslrootcert':db.certifi.where()}
    db._ipv4_connect(dialect,None,[],params)
    assert dialect.connect.call_args.kwargs['sslrootcert']==params['sslrootcert']
    assert dialect.connect.call_args.kwargs['host']=='db.example.invalid'
    assert dialect.connect.call_args.kwargs['hostaddr']=='192.0.2.1'

def test_development_sqlite(monkeypatch,tmp_path):
    monkeypatch.setenv('APP_ENV','development')
    engine,_=db.connect('sqlite:///'+str(tmp_path/'test.db'))
    try:
        with engine.connect() as c: assert c.exec_driver_sql('SELECT 1').scalar()==1
    finally: engine.dispose()
