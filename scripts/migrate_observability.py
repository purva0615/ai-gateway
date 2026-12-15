"""Preview or explicitly apply only the observability migration."""
import argparse
import os
from pathlib import Path
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from gateway.db import connect

ROOT = Path(__file__).resolve().parents[1]
PREVIOUS = '0003_runtime_prompts'
TARGET = '0004_observability'
COLUMNS = {'requests': ('max_output_tokens', 'estimated_input_tokens', 'tools_requested', 'structured_output_requested', 'streamed', 'cache_state', 'outcome', 'first_output_ms', 'quota_scope'),
           'attempts': ('reserved_tokens', 'app_accounted_tokens', 'provider_accounted_tokens', 'trusted_total_tokens')}


def database_url():
    if os.getenv('DATABASE_URL'):
        return os.environ['DATABASE_URL']
    path = ROOT / '.env'
    if path.is_file():
        for raw in path.read_text(encoding='utf-8-sig').splitlines():
            key, sep, value = raw.partition('=')
            if sep and key.strip() == 'DATABASE_URL' and value.strip():
                return value.strip()
    raise SystemExit('DATABASE_URL is required; no implicit SQLite target')


def report(engine):
    with engine.connect() as conn:
        db, schema = conn.execute(text('SELECT current_database(), current_schema()')).one()
        revision = conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one()
        print('Database dialect: postgresql')
        print('Database/schema:', db, schema)
        print('Revision:', revision)
        complete = True
        inspector = inspect(conn)
        for table, names in COLUMNS.items():
            columns = {c['name']: c for c in inspector.get_columns(table, schema=schema)}
            for name in names:
                col = columns.get(name)
                print(f'{table}.{name}: {str(col["type"]) + (" NULLABLE" if col["nullable"] else " NOT NULL") if col else "missing"}')
                complete = complete and col is not None and col['nullable']
        return revision, complete


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    url = database_url()
    engine, _ = connect(url)
    try:
        if engine.dialect.name != 'postgresql':
            raise SystemExit('Refusing non-PostgreSQL target')
        print('Mode:', 'APPLY' if args.apply else 'PREVIEW (no schema changes)')
        revision, complete = report(engine)
        if args.apply:
            if revision not in (PREVIOUS, TARGET):
                raise SystemExit('Unexpected migration revision; no changes applied')
            if revision == TARGET:
                if not complete:
                    raise SystemExit('Target revision is present but columns are missing; inspect manually')
                print('Already migrated; no changes applied')
                return
            os.environ['DATABASE_URL'] = url
            config = Config(str(ROOT / 'alembic.ini'))
            config.set_main_option('script_location', str(ROOT / 'migrations'))
            command.upgrade(config, TARGET)
            print('Migration complete:')
            new_revision, complete = report(engine)
            if new_revision != TARGET or not complete:
                raise SystemExit('Post-migration verification failed; inspect manually')
    finally:
        engine.dispose()


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        # Avoid printing connection URLs or provider credentials in diagnostics.
        raise SystemExit(f'Migration check failed ({type(exc).__name__}); inspect locally before retrying') from None
