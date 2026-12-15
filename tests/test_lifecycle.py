import asyncio
import sys
import types
from unittest.mock import AsyncMock, Mock
import pytest
from fastapi.testclient import TestClient
from gateway.lifecycle import close_resource
from gateway import main

@pytest.mark.asyncio
async def test_close_success():
    close=AsyncMock()
    assert await close_resource('resource',close)
    close.assert_awaited_once()

@pytest.mark.asyncio
async def test_close_failure_redacts_exception(caplog):
    assert not await close_resource('Redis',AsyncMock(side_effect=TimeoutError('secret-url')))
    assert 'Redis cleanup failed (TimeoutError)' in caplog.text
    assert 'secret-url' not in caplog.text

@pytest.mark.asyncio
async def test_close_timeout():
    async def slow():
        await asyncio.sleep(60)
    assert not await close_resource('resource',slow,timeout=.01)

@pytest.mark.asyncio
async def test_close_does_not_swallow_cancellation():
    with pytest.raises(asyncio.CancelledError):
        await close_resource('resource',AsyncMock(side_effect=asyncio.CancelledError))

@pytest.mark.parametrize('startup_failure',[False,True])
def test_lifespan_cleanup(tmp_path,monkeypatch,startup_failure):
    fake=types.SimpleNamespace(ping=AsyncMock(side_effect=RuntimeError('ping failed') if startup_failure else None),aclose=AsyncMock(side_effect=TimeoutError('close failed')))
    package=types.ModuleType('redis'); package.__path__=[]
    sub=types.ModuleType('redis.asyncio');sub.from_url=Mock(return_value=fake);package.asyncio=sub
    monkeypatch.setitem(sys.modules,'redis',package);monkeypatch.setitem(sys.modules,'redis.asyncio',sub)
    monkeypatch.setenv('REDIS_URL','rediss://test.invalid')
    monkeypatch.setenv('ADMIN_TOKEN','test-admin-token-0000000000000000000000')
    monkeypatch.setenv('APP_ENV','development')
    monkeypatch.setenv('AUTO_CREATE_SCHEMA','1')
    monkeypatch.setenv('REPORT_SCHEDULER_ENABLED','0')
    engine,session=main.connect('sqlite:///'+str(tmp_path/'lifecycle.db'))
    dispose=Mock(wraps=engine.dispose);monkeypatch.setattr(engine,'dispose',dispose)
    monkeypatch.setattr(main,'connect',lambda *_:(engine,session))
    app=main.create_app()
    if startup_failure:
        with pytest.raises(RuntimeError,match='ping failed'):
            with TestClient(app): pass
    else:
        with TestClient(app) as client:
            assert client.get('/ready').status_code==200
    fake.aclose.assert_awaited_once()
    assert app.state.http.is_closed
    dispose.assert_called_once()
