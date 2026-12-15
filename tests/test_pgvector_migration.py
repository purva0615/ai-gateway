from pathlib import Path
import importlib.util
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_sqlite_upgrade_and_downgrade(tmp_path, monkeypatch):
    db = tmp_path / 'migration.db'
    url = 'sqlite:///' + db.as_posix()
    monkeypatch.setenv('DATABASE_URL', url)
    monkeypatch.chdir(ROOT)
    cfg = Config(str(ROOT / 'alembic.ini'))
    command.upgrade(cfg, '0001_initial')
    engine = create_engine(url)
    with engine.begin() as c:
        c.execute(text("INSERT INTO counters (id,value) VALUES ('sentinel',42)"))
    command.upgrade(cfg, '0002_pgvector_cache')
    with engine.connect() as c:
        assert c.scalar(text('SELECT version_num FROM alembic_version')) == '0002_pgvector_cache'
        assert c.scalar(text("SELECT value FROM counters WHERE id='sentinel'")) == 42
        assert c.scalar(text("SELECT count(*) FROM sqlite_master WHERE name='cache_vectors'")) == 0
    command.upgrade(cfg, '0002_pgvector_cache')
    command.downgrade(cfg, '0001_initial')
    with engine.connect() as c:
        assert c.scalar(text('SELECT version_num FROM alembic_version')) == '0001_initial'
        assert c.scalar(text("SELECT value FROM counters WHERE id='sentinel'")) == 42
    engine.dispose()


def test_postgresql_downgrade_refuses(monkeypatch):
    spec = importlib.util.spec_from_file_location('vector_migration', ROOT / 'migrations/versions/0002_pgvector_cache.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    from types import SimpleNamespace
    monkeypatch.setattr(module.op, 'get_bind', lambda: SimpleNamespace(dialect=SimpleNamespace(name='postgresql')))
    with pytest.raises(RuntimeError, match='Non-destructive'):
        module.downgrade()
