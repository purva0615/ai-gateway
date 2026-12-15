from unittest.mock import Mock
import pytest
from fastapi.testclient import TestClient
from gateway import main
from test_startup_reliability import launcher

@pytest.mark.parametrize('explicit,expected', [(None,'0'),('1','1'),('0','0')])
def test_launcher_schema_policy(monkeypatch, explicit, expected):
    if explicit is None:
        monkeypatch.setenv('AUTO_CREATE_SCHEMA', '0')
        monkeypatch.delenv('AUTO_CREATE_SCHEMA')
    else: monkeypatch.setenv('AUTO_CREATE_SCHEMA', explicit)
    monkeypatch.setattr(launcher,'load_environment',Mock())
    monkeypatch.setattr(launcher,'migrate',Mock(return_value=True))
    def execv(*args):
        assert launcher.os.environ['AUTO_CREATE_SCHEMA']==expected
    monkeypatch.setattr(launcher.os,'execv',execv)
    assert launcher.main()==0

@pytest.mark.parametrize('mode,explicit,creates', [('development',None,True),('development','0',False),('development','1',True),('production',None,False)])
def test_schema_policy(tmp_path,monkeypatch,mode,explicit,creates):
    monkeypatch.setenv('APP_ENV',mode)
    monkeypatch.setenv('ADMIN_TOKEN', 'x' * 64)
    monkeypatch.setenv('REPORT_SCHEDULER_ENABLED','0')
    monkeypatch.delenv('REDIS_URL',raising=False)
    if explicit is None: monkeypatch.delenv('AUTO_CREATE_SCHEMA',raising=False)
    else: monkeypatch.setenv('AUTO_CREATE_SCHEMA',explicit)
    url='sqlite:///'+str(tmp_path/'schema.db')
    if mode=='production':
        from test_production_security import configure_production, mock_database, fake_redis
        configure_production(monkeypatch)
        engine,session=mock_database(monkeypatch,tmp_path)
        fake_redis(monkeypatch)
    else:
        engine,session=main.connect(url)
    main.Base.metadata.create_all(engine)
    create=Mock(wraps=main.Base.metadata.create_all)
    monkeypatch.setattr(main.Base.metadata,'create_all',create)
    monkeypatch.setattr(main,'connect',lambda *_:(engine,session))
    app=main.create_app() if mode=='production' else main.create_app(database_url=url,registry=[])
    with TestClient(app) as client:
        assert client.get('/ready').status_code==200
    assert create.call_count==int(creates)

def test_skipped_schema_still_requires_connection(tmp_path,monkeypatch):
    monkeypatch.setenv('AUTO_CREATE_SCHEMA','0')
    monkeypatch.setenv('APP_ENV','development')
    monkeypatch.delenv('REDIS_URL',raising=False)
    engine,session=main.connect('sqlite:///'+str(tmp_path/'schema.db'))
    monkeypatch.setattr(engine,'connect',Mock(side_effect=RuntimeError('database unavailable')))
    monkeypatch.setattr(main,'connect',lambda *_:(engine,session))
    with pytest.raises(RuntimeError,match='database unavailable'):
        with TestClient(main.create_app(registry=[])): pass
