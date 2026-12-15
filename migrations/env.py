import os
from alembic import context
from sqlalchemy.exc import OperationalError
from gateway.db import Base, connect


def retryable_connection(exc):
    # SQLSTATE class 08 = connection exception; 57P03 = cannot connect now.
    # Drivers may omit SQLSTATE for DNS/socket/handshake failures. Bound retries
    # in that case too. Never retry a known authentication/configuration error.
    code = getattr(exc.orig, 'sqlstate', None)
    return code is None or code.startswith('08') or code == '57P03'


eng, _ = connect()
try:
    try:
        connection = eng.connect()
    except OperationalError as exc:
        if os.getenv('GATEWAY_MANAGED_MIGRATION') == '1' and eng.dialect.name == 'postgresql' and retryable_connection(exc):
            raise SystemExit(75) from None
        raise
    # No retry marker after connection: migration failures are not retried.
    with connection:
        context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()
finally:
    eng.dispose()
