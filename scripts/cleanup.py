"""Preview or explicitly purge expired cache, orphan vectors and old counters.
Run from the project root: python -m scripts.cleanup [--apply].
Stop all gateway instances before --apply; never run against a test DB by accident.
"""
import argparse
from datetime import datetime, timezone, timedelta
import os
from pathlib import Path
import time
from sqlalchemy import delete, select, func, text, inspect
from gateway.db import connect, Cache, Counter


def maintenance(s, *, apply=False, now=None):
    now = time.time() if now is None else now
    cutoff = (datetime.fromtimestamp(now, timezone.utc)-timedelta(days=40)).strftime('%Y%m%d')
    expired = Cache.expires <= now
    entries = s.scalar(select(func.count()).select_from(Cache).where(expired))
    vectors = 0
    # Table may be absent (SQLite or PostgreSQL without pgvector). No extension creation.
    if inspect(s.connection()).has_table('cache_vectors'):
        predicate = 'NOT EXISTS (SELECT 1 FROM cache_entries c WHERE c.id=cache_vectors.id AND c.expires>:now)'
        vectors = s.execute(text('SELECT COUNT(*) FROM cache_vectors WHERE '+predicate), {'now':now}).scalar_one()
        if apply:
            s.execute(text('DELETE FROM cache_vectors WHERE '+predicate), {'now':now})
    # Only recognized fixed-window counters with valid UTC date suffixes.
    ids = []
    for ident in s.scalars(select(Counter.id)):
        if not any(tag in ident for tag in (':rpm:', ':day:', ':req:')):
            continue
        suffix = ident.rsplit(':',1)[-1]
        if len(suffix) not in (8,12) or not suffix.isascii() or not suffix.isdigit():
            continue
        try:
            datetime.strptime(suffix, '%Y%m%d' if len(suffix)==8 else '%Y%m%d%H%M')
        except ValueError:
            continue
        if suffix[:8] < cutoff:
            ids.append(ident)
    if apply:
        s.execute(delete(Cache).where(expired))
        for i in ids:
            s.execute(delete(Counter).where(Counter.id==i))
    return {'expired_cache_entries':entries, 'expired_or_orphan_vectors':vectors, 'old_fixed_window_counters':len(ids)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true',help='Commit cleanup; stop all gateway instances first')
    args=parser.parse_args()
    url=os.getenv('DATABASE_URL')
    if not url and Path('.env').is_file():
        for raw in Path('.env').read_text(encoding='utf-8').splitlines():
            line=raw.strip()
            if line.startswith('DATABASE_URL='):
                url=line.split('=',1)[1].strip()
                break
    if not url:
        raise SystemExit('DATABASE_URL is required in the environment or .env; refusing implicit database selection.')
    eng,S=connect(url)
    try:
        print('Database dialect:',eng.dialect.name,'| Mode:', 'APPLY' if args.apply else 'PREVIEW (no deletes)')
        with S.begin() as s:
            result=maintenance(s,apply=args.apply)
        for key,value in result.items(): print(f'{key}: {value}')
    finally:
        eng.dispose()


if __name__=='__main__':
    main()
