import os, uuid, socket
from datetime import datetime, timezone
from pathlib import Path
from .production_security import environment, database_transport, ConfigurationError
from sqlalchemy.engine import make_url
import certifi
from sqlalchemy import event, create_engine, String, Integer, Float, Boolean, Text, ForeignKey, UniqueConstraint, Index
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds')
def uid(): return uuid.uuid4().hex
class Base(DeclarativeBase): pass
class Application(Base):
    __tablename__='applications'
    id:Mapped[str]=mapped_column(String(32),primary_key=True,default=uid)
    name:Mapped[str]=mapped_column(String(100),unique=True)
    rpm:Mapped[int]=mapped_column(Integer,default=10)
    daily_tokens:Mapped[int]=mapped_column(Integer,default=20000)
    monthly_tokens:Mapped[int]=mapped_column(Integer,default=200000)
    policy:Mapped[str]=mapped_column(Text,default='[]')
    cache:Mapped[bool]=mapped_column(Boolean,default=False)
    enabled:Mapped[bool]=mapped_column(Boolean,default=True)
    created:Mapped[str]=mapped_column(String(40),default=now)
class Key(Base):
    __tablename__='api_keys'
    id:Mapped[str]=mapped_column(String(32),primary_key=True,default=uid)
    app_id:Mapped[str]=mapped_column(ForeignKey('applications.id'),index=True)
    digest:Mapped[str]=mapped_column(String(64),unique=True,index=True)
    prefix:Mapped[str]=mapped_column(String(16))
    revoked:Mapped[bool]=mapped_column(Boolean,default=False)
    created:Mapped[str]=mapped_column(String(40),default=now)
    last_used:Mapped[str|None]=mapped_column(String(40),nullable=True)
class RequestLog(Base):
    __tablename__='requests'
    id:Mapped[str]=mapped_column(String(32),primary_key=True,default=uid)
    app_id:Mapped[str]=mapped_column(ForeignKey('applications.id'),index=True)
    requested:Mapped[str]=mapped_column(String(100))
    selected:Mapped[str|None]=mapped_column(String(100),nullable=True)
    status:Mapped[str]=mapped_column(String(32),default='pending')
    latency:Mapped[float]=mapped_column(Float,default=0)
    cached:Mapped[bool]=mapped_column(Boolean,default=False)
    max_output_tokens:Mapped[int|None]=mapped_column(Integer,nullable=True)
    estimated_input_tokens:Mapped[int|None]=mapped_column(Integer,nullable=True)
    tools_requested:Mapped[bool|None]=mapped_column(Boolean,nullable=True)
    structured_output_requested:Mapped[bool|None]=mapped_column(Boolean,nullable=True)
    streamed:Mapped[bool|None]=mapped_column(Boolean,nullable=True)
    cache_state:Mapped[str|None]=mapped_column(String(32),nullable=True)
    outcome:Mapped[str|None]=mapped_column(String(32),nullable=True)
    first_output_ms:Mapped[float|None]=mapped_column(Float,nullable=True)
    quota_scope:Mapped[str|None]=mapped_column(String(40),nullable=True)
    prompt_name:Mapped[str|None]=mapped_column(String(100),nullable=True)
    prompt_version:Mapped[int|None]=mapped_column(Integer,nullable=True)
    prompt_template_sha256:Mapped[str|None]=mapped_column(String(64),nullable=True)
    created:Mapped[str]=mapped_column(String(40),default=now,index=True)
class Attempt(Base):
    __tablename__='attempts'
    id:Mapped[str]=mapped_column(String(32),primary_key=True,default=uid)
    request_id:Mapped[str]=mapped_column(ForeignKey('requests.id'),index=True)
    provider:Mapped[str]=mapped_column(String(30))
    model:Mapped[str]=mapped_column(String(100))
    status:Mapped[str]=mapped_column(String(40))
    latency:Mapped[float]=mapped_column(Float,default=0)
    input_tokens:Mapped[int]=mapped_column(Integer,default=0)
    output_tokens:Mapped[int]=mapped_column(Integer,default=0)
    estimated:Mapped[bool]=mapped_column(Boolean,default=True)
    reserved_tokens:Mapped[int|None]=mapped_column(Integer,nullable=True)
    app_accounted_tokens:Mapped[int|None]=mapped_column(Integer,nullable=True)
    provider_accounted_tokens:Mapped[int|None]=mapped_column(Integer,nullable=True)
    trusted_total_tokens:Mapped[int|None]=mapped_column(Integer,nullable=True)
    cost:Mapped[float|None]=mapped_column(Float,nullable=True)
    created:Mapped[str]=mapped_column(String(40),default=now)
class Counter(Base):
    __tablename__='counters'
    id:Mapped[str]=mapped_column(String(150),primary_key=True)
    value:Mapped[int]=mapped_column(Integer,default=0)
class Health(Base):
    __tablename__='provider_health'
    id:Mapped[str]=mapped_column(String(100),primary_key=True)
    until:Mapped[float]=mapped_column(Float,default=0)
class Cache(Base):
    __tablename__='cache_entries'
    id:Mapped[str]=mapped_column(String(64),primary_key=True)
    app_id:Mapped[str]=mapped_column(ForeignKey('applications.id'),index=True)
    scope:Mapped[str]=mapped_column(String(64),index=True)
    response:Mapped[str]=mapped_column(Text)
    embedding:Mapped[str|None]=mapped_column(Text,nullable=True)
    expires:Mapped[float]=mapped_column(Float)
class Prompt(Base):
    __tablename__='prompts'
    id:Mapped[str]=mapped_column(String(32),primary_key=True,default=uid)
    app_id:Mapped[str]=mapped_column(ForeignKey('applications.id'),index=True)
    name:Mapped[str]=mapped_column(String(100))
    version:Mapped[int]=mapped_column(Integer)
    template:Mapped[str]=mapped_column(Text)
    created:Mapped[str]=mapped_column(String(40),default=now)
    __table_args__=(UniqueConstraint('app_id','name','version'),)
class Audit(Base):
    __tablename__='audit_logs'
    id:Mapped[str]=mapped_column(String(32),primary_key=True,default=uid)
    action:Mapped[str]=mapped_column(String(80))
    target:Mapped[str]=mapped_column(String(100))
    created:Mapped[str]=mapped_column(String(40),default=now)
class Evaluation(Base):
    __tablename__='evaluations'
    id:Mapped[str]=mapped_column(String(32),primary_key=True,default=uid)
    model:Mapped[str]=mapped_column(String(100))
    result:Mapped[str]=mapped_column(Text)
    created:Mapped[str]=mapped_column(String(40),default=now)

class BudgetSettings(Base):
    __tablename__='budget_settings'
    app_id:Mapped[str]=mapped_column(ForeignKey('applications.id'),primary_key=True)
    enabled:Mapped[bool]=mapped_column(Boolean,default=False)
    daily_threshold:Mapped[int]=mapped_column(Integer)
    monthly_threshold:Mapped[int]=mapped_column(Integer)
class BudgetNotification(Base):
    __tablename__='budget_notifications'
    id:Mapped[str]=mapped_column(String(32),primary_key=True,default=uid)
    app_id:Mapped[str]=mapped_column(ForeignKey('applications.id'),index=True)
    window:Mapped[str]=mapped_column(String(8))
    window_key:Mapped[str]=mapped_column(String(8))
    threshold:Mapped[int]=mapped_column(Integer)
    accounted_tokens:Mapped[int]=mapped_column(Integer)
    token_limit:Mapped[int]=mapped_column(Integer)
    created:Mapped[str]=mapped_column(String(40),default=now)
    read:Mapped[bool]=mapped_column(Boolean,default=False)
    __table_args__=(UniqueConstraint('app_id','window','window_key',name='uq_budget_window'),)

class ReportSettings(Base):
    __tablename__='report_settings'
    app_id:Mapped[str]=mapped_column(ForeignKey('applications.id'),primary_key=True)
    enabled:Mapped[bool]=mapped_column(Boolean,default=False)
    frequency:Mapped[str]=mapped_column(String(16),default='weekly')
    local_time:Mapped[str]=mapped_column(String(5),default='09:00')
    timezone:Mapped[str]=mapped_column(String(64),default='UTC')
    revision:Mapped[str]=mapped_column(String(32),default=uid)
    next_run:Mapped[str|None]=mapped_column(String(40),nullable=True,index=True)
    last_result:Mapped[str|None]=mapped_column(String(40),nullable=True)
    last_run:Mapped[str|None]=mapped_column(String(40),nullable=True)

class ClientReport(Base):
    __tablename__='client_reports'
    id:Mapped[str]=mapped_column(String(32),primary_key=True,default=uid)
    app_id:Mapped[str]=mapped_column(ForeignKey('applications.id'),index=True)
    source:Mapped[str]=mapped_column(String(12))
    dedup_key:Mapped[str]=mapped_column(String(80))
    period_start:Mapped[str]=mapped_column(String(10))
    period_end:Mapped[str]=mapped_column(String(10))
    scheduled_for:Mapped[str|None]=mapped_column(String(40),nullable=True)
    created:Mapped[str]=mapped_column(String(40),default=now)
    payload:Mapped[str]=mapped_column(Text)
    __table_args__=(UniqueConstraint('app_id','dedup_key',name='uq_client_report_slot'),)

def _ipv4_connect(dialect, conn_rec, cargs, cparams):
    """Resolve each new physical connection; let psycopg handle address failover.

    Keep the original hostname for TLS/SNI and authentication. Do not mutate
    SQLAlchemy's reusable connection parameters or override explicit routing.
    """
    host = cparams.get('host')
    if (cargs or not isinstance(host, str) or not host or ',' in host
            or host.startswith('/') or cparams.get('hostaddr')
            or cparams.get('service') or os.getenv('PGHOSTADDR')
            or os.getenv('PGSERVICE')):
        return None
    port = cparams.get('port') or os.getenv('PGPORT') or 5432
    if ',' in str(port):
        return None
    try:
        addresses = list(dict.fromkeys(
            result[4][0] for result in socket.getaddrinfo(
                host, port, socket.AF_INET, socket.SOCK_STREAM)))
    except OSError:
        raise dialect.dbapi.OperationalError('IPv4 database DNS resolution failed') from None
    if not addresses:
        raise dialect.dbapi.OperationalError('No IPv4 database addresses available')
    params = dict(cparams)
    params['host'] = ','.join([host] * len(addresses))
    params['hostaddr'] = ','.join(addresses)
    params['port'] = ','.join([str(port)] * len(addresses))
    return dialect.connect(*cargs, **params)

def connect(url=None):
    ca_args = {}
    if environment() == 'production':
        url = database_transport(url if url is not None else os.getenv('DATABASE_URL'))
        if make_url(url).query.get('sslrootcert') == 'certifi':
            # Resolve only the installed, pinned CA bundle; never an operator path.
            try:
                bundle = Path(certifi.where())
                if not bundle.is_file() or bundle.stat().st_size == 0:
                    raise ValueError
            except Exception:
                raise ConfigurationError('Production certifi CA bundle unavailable') from None
            ca_args['sslrootcert'] = str(bundle)
            url = make_url(url).difference_update_query(['sslrootcert']).render_as_string(hide_password=False)
    if not url:
        p=Path(os.getenv('DATA_DIR','data')); p.mkdir(parents=True,exist_ok=True)
        url=os.getenv('DATABASE_URL',f'sqlite:///{p}/gateway.db')
    if url.startswith('postgres://'): url=url.replace('postgres://','postgresql+psycopg://',1)
    if url.startswith('postgresql://'): url=url.replace('postgresql://','postgresql+psycopg://',1)
    eng=create_engine(url,pool_pre_ping=True,**({'connect_args':{'check_same_thread':False,'timeout':20}} if url.startswith('sqlite') else {'pool_size':3,'max_overflow':2, **({'connect_args':{'connect_timeout':10, **ca_args}} if url.startswith('postgresql+psycopg://') else {})}))
    if eng.dialect.name=='postgresql' and eng.dialect.driver=='psycopg' and os.getenv('DATABASE_PREFER_IPV4')=='1':
        event.listen(eng, 'do_connect', _ipv4_connect)
    if eng.dialect.name=='sqlite':
        @event.listens_for(eng,'connect')
        def pragma(conn,_):
            conn.execute('PRAGMA foreign_keys=ON'); conn.execute('PRAGMA journal_mode=WAL')
    return eng,sessionmaker(eng,expire_on_commit=False)
