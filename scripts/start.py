"""Local or explicit production launcher with bounded migration startup."""
import os
import pathlib
import subprocess
import sys
import time

MIGRATION_TIMEOUT = 45
MAX_ATTEMPTS = 3
RETRY_CONNECTION = 75


def announce(message):
    print(f'[STARTUP] {message}', flush=True)


def load_environment(path=pathlib.Path('.env')):
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, val = line.split('=', 1)
        if val and not os.getenv(key.strip()):
            os.environ[key.strip()] = val.strip()


def migrate():
    env = dict(os.environ, GATEWAY_MANAGED_MIGRATION='1')
    for attempt in range(1, MAX_ATTEMPTS + 1):
        started = time.monotonic()
        announce(f'Database migration check {attempt}/{MAX_ATTEMPTS}')
        try:
            result = subprocess.run(
                [sys.executable, '-m', 'alembic', 'upgrade', 'head'],
                env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=MIGRATION_TIMEOUT, check=False,
            )
        except subprocess.TimeoutExpired:
            announce('Migration check timed out; stopped. Inspect database connectivity and migration state before retrying.')
            return False
        elapsed = time.monotonic() - started
        if result.returncode == 0:
            announce(f'Database migration check completed ({elapsed:.2f}s)')
            return True
        if result.returncode != RETRY_CONNECTION:
            announce(f'Migration check failed (exit {result.returncode}, {elapsed:.2f}s); no automatic retry.')
            return False
        if attempt < MAX_ATTEMPTS:
            delay = 2 ** (attempt - 1)
            announce(f'Database connection unavailable ({elapsed:.2f}s); retrying in {delay}s')
            time.sleep(delay)
        else:
            announce('Database connection unavailable; retry budget exhausted.')
    return False


def main(production=False):
    started = time.monotonic()
    try:
        # Direct script invocation may not have the project root on sys.path.
        root = str(pathlib.Path(__file__).resolve().parents[1])
        if root not in sys.path:
            sys.path.insert(0, root)
        from gateway.config import Model
        from gateway.production_security import (ConfigurationError, environment,
                                                   validate_production, production_port)
        try:
            if production:
                # Do not read a local .env in a hosted process.
                validate_production(Model)
                host, port = '0.0.0.0', production_port()
                extra = ['--no-proxy-headers']
            else:
                if os.getenv('APP_ENV') == 'production':
                    raise ConfigurationError('Use --production for production startup')
                load_environment()
                if environment() != 'development':
                    raise ConfigurationError('Use --production with injected environment settings')
                host, port, extra = '127.0.0.1', '8000', []
        except ConfigurationError as exc:
            announce(f'Configuration rejected: {exc}')
            return 1
        announce('Configuration loaded and startup policy validated')
        if not migrate():
            return 1
        # Alembic has completed successfully; avoid duplicate DDL inspection.
        os.environ.setdefault('AUTO_CREATE_SCHEMA', '0')
        announce(f'Launching Uvicorn (pre-server startup {time.monotonic()-started:.2f}s)')
        os.execv(sys.executable, [sys.executable, '-m', 'uvicorn', 'gateway.main:app',
                                 '--host', host, '--port', port, '--no-access-log', *extra])
    except KeyboardInterrupt:
        announce('Startup interrupted')
        return 130
    except Exception as exc:
        announce(f'Launcher failed ({type(exc).__name__})')
        return 1
    return 0


if __name__ == '__main__':
    args = sys.argv[1:]
    if args not in ([], ['--production']):
        announce('Usage: python -m scripts.start [--production]')
        raise SystemExit(2)
    raise SystemExit(main(production=bool(args)))
