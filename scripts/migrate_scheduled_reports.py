"""Preview or explicitly apply only the scheduled reports migration."""
import argparse
import os
from pathlib import Path
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from gateway.db import connect

ROOT = Path(__file__).resolve().parents[1]
PREVIOUS = '0005_budget_notifications'
TARGET = '0006_scheduled_reports'
TABLES = {'report_settings': {'app_id','enabled','frequency','local_time','timezone','revision','next_run','last_result','last_run'}, 'client_reports': {'id','app_id','source','dedup_key','period_start','period_end','scheduled_for','created','payload'}}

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
        for table, names in TABLES.items():
            exists = inspector.has_table(table, schema=schema)
            columns = {c['name'] for c in inspector.get_columns(table,schema=schema)} if exists else set()
            ok = names <= columns
            print(f'{table}: '+ ('present' if ok else 'missing or incomplete'))
            complete = complete and ok
        if complete:
            unique = inspector.get_unique_constraints('client_reports',schema=schema)
            ok = any(set(c['column_names'])=={'app_id','dedup_key'} for c in unique)
            print('Report uniqueness constraint:', ok)
            complete = complete and ok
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
                    raise SystemExit('Target revision is present but tables or constraints are missing; inspect manually')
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
