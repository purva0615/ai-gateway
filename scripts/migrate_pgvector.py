"""Inspect or explicitly migrate the configured PostgreSQL database; never use implicit SQLite."""
import argparse
import os
from pathlib import Path
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from gateway.db import connect


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--apply', action='store_true')
    args = p.parse_args()
    url = os.getenv('DATABASE_URL')
    if not url and Path('.env').is_file():
        for raw in Path('.env').read_text(encoding='utf-8').splitlines():
            if raw.strip().startswith('DATABASE_URL='):
                url = raw.strip().split('=', 1)[1].strip()
                break
    if not url:
        raise SystemExit('DATABASE_URL is required')
    eng, _ = connect(url)
    try:
        if eng.dialect.name != 'postgresql':
            raise SystemExit('Refusing non-PostgreSQL target')
        def report():
            with eng.connect() as c:
                print('Database dialect: postgresql')
                print('Database/schema:', *c.execute(text('SELECT current_database(), current_schema()')).one())
                for label, sql in [('Revision', "SELECT version_num FROM alembic_version"), ('Vector extension', "SELECT extversion FROM pg_extension WHERE extname='vector'"), ('Vector table', "SELECT to_regclass('cache_vectors')")]:
                    if label == 'Revision' and not c.scalar(text("SELECT to_regclass('alembic_version')")):
                        print('Revision: not initialized'); continue
                    print(label+':', c.scalar(text(sql)))
                if c.scalar(text("SELECT to_regclass('cache_vectors')")):
                    print('Vector rows:', c.scalar(text('SELECT count(*) FROM cache_vectors')))
                    print('Embedding type:', c.scalar(text("SELECT format_type(atttypid,atttypmod) FROM pg_attribute WHERE attrelid=to_regclass('cache_vectors') AND attname='embedding' AND NOT attisdropped")))
                    print('Foreign keys:', c.execute(text("SELECT conname, pg_get_constraintdef(oid), convalidated FROM pg_constraint WHERE conrelid=to_regclass('cache_vectors') AND contype='f' ORDER BY conname")).all())
                    if c.scalar(text("SELECT to_regclass('cache_entries')")):
                        print('Orphan vectors:', c.scalar(text('SELECT count(*) FROM cache_vectors v WHERE NOT EXISTS (SELECT 1 FROM cache_entries c WHERE c.id=v.id)')))
        print('Mode:', 'APPLY' if args.apply else 'PREVIEW (no schema changes)')
        report()
        if args.apply:
            os.environ['DATABASE_URL'] = url
            command.upgrade(Config('alembic.ini'), 'head')
            print('Migration complete:')
            report()
    finally:
        eng.dispose()


if __name__ == '__main__':
    main()
