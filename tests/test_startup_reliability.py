import importlib.util
from pathlib import Path
import runpy
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock, MagicMock
import pytest
from sqlalchemy.exc import OperationalError

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('startup_launcher', ROOT / 'scripts/start.py')
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


def test_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv('EMBEDDING_DAILY_REQUEST_LIMIT', '5')
    monkeypatch.delenv('STARTUP_TEST_VALUE', raising=False)
    path = tmp_path / '.env'
    path.write_text('EMBEDDING_DAILY_REQUEST_LIMIT=20\nSTARTUP_TEST_VALUE=ok\n')
    launcher.load_environment(path)
    assert launcher.os.environ['EMBEDDING_DAILY_REQUEST_LIMIT'] == '5'
    assert launcher.os.environ['STARTUP_TEST_VALUE'] == 'ok'


@pytest.mark.parametrize('codes,expected,delays', [([0], True, []), ([75,0], True,[1]), ([75,75,0],True,[1,2]), ([75,75,75],False,[1,2]), ([1],False,[]), ([75,1],False,[1])])
def test_migration_attempts(monkeypatch, codes, expected, delays):
    run = Mock(side_effect=[SimpleNamespace(returncode=c) for c in codes])
    sleep = Mock()
    monkeypatch.setattr(launcher.subprocess,'run',run)
    monkeypatch.setattr(launcher.time,'sleep',sleep)
    assert launcher.migrate() is expected
    assert run.call_count == len(codes)
    assert [c.args[0] for c in sleep.call_args_list] == delays
    for call in run.call_args_list:
        assert call.kwargs['timeout'] == 45
        assert call.kwargs['env']['GATEWAY_MANAGED_MIGRATION'] == '1'
        assert call.kwargs['stdout'] == subprocess.DEVNULL
        assert call.kwargs['stderr'] == subprocess.DEVNULL


def test_timeout_no_retry(monkeypatch, capsys):
    run = Mock(side_effect=subprocess.TimeoutExpired('secret-url',45))
    monkeypatch.setattr(launcher.subprocess,'run',run)
    assert not launcher.migrate()
    assert run.call_count == 1
    assert 'secret-url' not in capsys.readouterr().out


def test_interruption(monkeypatch, capsys):
    monkeypatch.setattr(launcher,'load_environment',Mock())
    monkeypatch.setattr(launcher,'migrate',Mock(side_effect=KeyboardInterrupt))
    execv=Mock(); monkeypatch.setattr(launcher.os,'execv',execv)
    assert launcher.main() == 130
    execv.assert_not_called()
    assert 'interrupted' in capsys.readouterr().out


def test_never_launch_on_failed_migration(monkeypatch):
    monkeypatch.setattr(launcher,'load_environment',Mock())
    monkeypatch.setattr(launcher,'migrate',Mock(return_value=False))
    execv=Mock(); monkeypatch.setattr(launcher.os,'execv',execv)
    assert launcher.main() == 1
    execv.assert_not_called()


@pytest.mark.parametrize('sqlstate,expected',[(None,75),('08001',75),('57P03',75),('28P01',None),('3D000',None)])
def test_migration_connection_classification(monkeypatch, sqlstate, expected):
    import gateway.db as db
    orig=Exception('private-url'); orig.sqlstate=sqlstate
    exc=OperationalError(None,None,orig)
    eng=Mock(); eng.dialect.name='postgresql'; eng.connect.side_effect=exc
    monkeypatch.setattr(db,'connect',lambda:(eng,None))
    monkeypatch.setenv('GATEWAY_MANAGED_MIGRATION','1')
    if expected is not None:
        with pytest.raises(SystemExit) as error:
            runpy.run_path(str(ROOT/'migrations/env.py'))
        assert error.value.code == expected
    else:
        with pytest.raises(OperationalError):
            runpy.run_path(str(ROOT/'migrations/env.py'))
    eng.dispose.assert_called_once()


def test_post_connect_migration_failure_never_marked_retryable(monkeypatch):
    import gateway.db as db
    from alembic import context
    eng=MagicMock(); eng.dialect.name='postgresql'
    monkeypatch.setattr(db,'connect',lambda:(eng,None))
    monkeypatch.setenv('GATEWAY_MANAGED_MIGRATION','1')
    monkeypatch.setattr(context,'configure',Mock(),raising=False)
    from contextlib import nullcontext
    monkeypatch.setattr(context,'begin_transaction',lambda:nullcontext(),raising=False)
    monkeypatch.setattr(context,'run_migrations',Mock(side_effect=OperationalError(None,None,Exception('connection lost'))),raising=False)
    with pytest.raises(OperationalError):
        runpy.run_path(str(ROOT/'migrations/env.py'))
    eng.dispose.assert_called_once()


def test_postgres_timeout_passed_to_engine(monkeypatch):
    import gateway.db as db
    eng=MagicMock(); eng.dialect.name='postgresql'
    create=Mock(return_value=eng)
    monkeypatch.setattr(db,'create_engine',create)
    db.connect('postgresql://example.invalid/db')
    assert create.call_args.kwargs['connect_args'] == {'connect_timeout':10}
