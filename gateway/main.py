import asyncio, os, time, json, hashlib, secrets, logging, statistics, math
from contextlib import asynccontextmanager, aclosing
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Literal, Any
import httpx
from .db_worker import DBWorker
from fastapi import FastAPI, Request, Depends, HTTPException, Query
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse, FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ConfigDict, field_validator, model_validator
from .api_boundary import APIBoundary, bearer_token, validate_tools, validate_calls, validate_choice, validate_format
from .abuse import AbusePolicy, AbuseLimiter, AdmissionGate, safe_abuse_scope
from sqlalchemy import select, func, text, delete, update
from .quota import Reservation, settle
from . import budget_notifications as bn
from . import reports as cr
from .analytics import AnalyticsError, period, build_usage
from .recommendations import recommend
from .telemetry import RequestTelemetry, quota_scope as safe_quota_scope, quota_snapshot
from .lifecycle import close_resource
from .embedding_quota import EmbeddingBypass, reservation_plan
from . import cache_security as cs
from .prompt_runtime import PromptReference, PromptError, resolve, find_prompt, variables_required
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import load_only
from .db import *
from .config import Model, models, admin_secret
from .production_security import environment, validate_production, ConfigurationError
from .browser_security import BrowserSecurity
from .routing_advisor import build_advice
from .providers import Demo, Compatible, ProviderError, usage, estimate_payload, trusted_total, generated_bytes
log=logging.getLogger('gateway')
GENERATION_TIMEOUT_SECONDS=60
STREAM_TIMEOUT_SECONDS=120

def digest(s): return hashlib.sha256(s.encode()).hexdigest()
def canonical(x): return json.dumps(x,sort_keys=True,ensure_ascii=False,separators=(',',':'))
def row(x, fields): return {k:getattr(x,k) for k in fields.split()}

class Message(BaseModel):
    model_config=ConfigDict(extra='forbid')
    role:Literal['system','user','assistant','tool','developer']
    content:str|None=Field(default=None,max_length=30000)
    tool_call_id:str|None=Field(default=None,max_length=256)
    tool_calls:list[dict]|None=None
    reasoning:str|None=Field(default=None,max_length=30000)
    extra_content:dict|None=None

    @field_validator('tool_calls')
    @classmethod
    def check_calls(cls, value):
        return validate_calls(value)

    @model_validator(mode='after')
    def check_message(self):
        if self.tool_calls and self.role != 'assistant':
            raise ValueError('Tool calls require assistant role')
        if self.role == 'tool' and not self.tool_call_id:
            raise ValueError('Tool result requires call ID')
        if self.tool_call_id is not None and self.role != 'tool':
            raise ValueError('Tool call ID requires tool role')
        return self

class Chat(BaseModel):
    model_config=ConfigDict(extra='forbid')
    model:str=Field(default='auto',max_length=100)
    messages:list[Message]=Field(min_length=1,max_length=100)
    temperature:float=Field(default=0.2,ge=0,le=2)
    max_tokens:int=Field(default=256,ge=1,le=4096)
    stream:bool=False
    tools:list[dict]|None=None
    tool_choice:str|dict|None=None
    response_format:dict|None=None
    prompt:PromptReference|None=None

    @field_validator('tools')
    @classmethod
    def check_tools(cls, value):
        return validate_tools(value)

    @field_validator('response_format')
    @classmethod
    def check_format(cls, value):
        return validate_format(value)

    @model_validator(mode='after')
    def check_choice(self):
        validate_choice(self.tool_choice, self.tools)
        return self
class AppIn(BaseModel):
    name:str=Field(min_length=1,max_length=100)
    rpm:int=Field(default=10,ge=1,le=120)
    daily_tokens:int=Field(default=20000,ge=1,le=2000000)
    monthly_tokens:int=Field(default=200000,ge=1,le=20000000)
    policy:list[str]=Field(default_factory=list,max_length=10)
    cache:bool=False
class AppPatch(BaseModel):
    rpm:int|None=Field(default=None,ge=1,le=120)
    daily_tokens:int|None=Field(default=None,ge=1,le=2000000)
    monthly_tokens:int|None=Field(default=None,ge=1,le=20000000)
    policy:list[str]|None=None
    cache:bool|None=None
    enabled:bool|None=None
class PromptIn(BaseModel):
    app_id:str
    name:str=Field(min_length=1,max_length=100)
    template:str=Field(min_length=1,max_length=12000)
class EvalIn(BaseModel):
    model:str='demo-primary'
    live:bool=False

APP_FIELDS='id name rpm daily_tokens monthly_tokens cache enabled created'
KEY_FIELDS='id app_id prefix revoked created last_used'
REQ_FIELDS='id app_id requested selected status latency cached created max_output_tokens estimated_input_tokens tools_requested structured_output_requested streamed cache_state outcome first_output_ms quota_scope prompt_name prompt_version prompt_template_sha256'
ATT_FIELDS='id request_id provider model status latency input_tokens output_tokens estimated cost created reserved_tokens app_accounted_tokens provider_accounted_tokens trusted_total_tokens'

def create_app(database_url=None, registry=None, provider_override=None, *, abuse_policy=None):
    production = environment() == 'production'
    if production and (registry is not None or provider_override is not None):
        raise ConfigurationError('Production does not permit in-process provider or registry overrides')
    catalog = validate_production(Model, database_url) if production else (registry if registry is not None else models())
    admin = admin_secret()
    policy=abuse_policy or AbusePolicy()
    distributed=os.getenv('ABUSE_DISTRIBUTED', '1' if os.getenv('APP_ENV')=='production' else '0')
    if distributed not in ('0','1'): raise RuntimeError('ABUSE_DISTRIBUTED must be 0 or 1')
    if os.getenv('APP_ENV')=='production' and distributed!='1': raise RuntimeError('Production requires distributed abuse limiting')
    abuse=AbuseLimiter(policy, distributed=distributed=='1')
    try:
        eng,Session=connect(database_url)
    except Exception as exc:
        if production:
            raise RuntimeError(f'Production database engine initialization failed: {type(exc).__name__}') from None
        raise
    lock=asyncio.Lock(); concurrent=asyncio.Semaphore(policy.inference_concurrency)
    # Match the existing base PostgreSQL pool size, without increasing it.
    db_work=DBWorker(3)
    @asynccontextmanager
    async def lifespan(app):
        app.state.redis=None
        client=None
        report_stop=asyncio.Event(); report_wake=asyncio.Event(); report_task=None
        app.state.report_wake=report_wake; app.state.report_loop=asyncio.get_running_loop()
        startup_log=logging.getLogger('uvicorn.error')
        startup_started=time.perf_counter()
        stage='database schema initialization'
        try:
            startup_log.info('Startup: %s',stage)
            auto_create = os.getenv('AUTO_CREATE_SCHEMA')
            if auto_create not in (None, '', '0', '1'):
                raise RuntimeError('AUTO_CREATE_SCHEMA must be 0 or 1')
            if auto_create == '1' or (not auto_create and os.getenv('APP_ENV') != 'production'):
                Base.metadata.create_all(eng)
                startup_log.info('Startup: schema creation/check completed (%.2fs)',time.perf_counter()-startup_started)
            else:
                # Alembic owns schema changes for managed launches. Still check connectivity.
                stage='database connectivity check'
                startup_log.info('Startup: schema creation skipped; checking database connectivity')
                with eng.connect() as connection:
                    connection.execute(text('SELECT 1'))
                startup_log.info('Startup: database connectivity check completed (%.2fs)',time.perf_counter()-startup_started)
            stage='HTTP client initialization'
            client=httpx.AsyncClient(timeout=httpx.Timeout(30,connect=5),limits=httpx.Limits(max_connections=16),follow_redirects=False,trust_env=not production,verify=True)
            app.state.adapters = ({name:Compatible(client) for name in {m.provider for m in catalog.values()}}
                if production else {'demo':Demo(),**{x:Compatible(client) for x in ('groq','gemini','ollama','openai')},**(provider_override or {})})
            app.state.http=client
            redis_url=os.getenv('REDIS_URL')
            if redis_url:
                import redis.asyncio as redis
                stage='Redis connection'
                redis_started=time.perf_counter()
                startup_log.info('Startup: %s',stage)
                tls_options = {'ssl_cert_reqs':'required','ssl_check_hostname':True} if production else {}
                app.state.redis=redis.from_url(redis_url,decode_responses=True,socket_timeout=2,socket_connect_timeout=3,**tls_options)
                pong = await asyncio.wait_for(app.state.redis.ping(),timeout=5)
                if production and pong is not True:
                    raise RuntimeError('Production Redis health check failed')
                startup_log.info('Startup: Redis connected (%.2fs)',time.perf_counter()-redis_started)
            stage='report scheduler initialization'
            if os.getenv('REPORT_SCHEDULER_ENABLED','1')=='1':
                report_task=asyncio.create_task(cr.scheduler(Session,report_stop,report_wake))
            startup_log.info('Startup: resources initialized (%.2fs)',time.perf_counter()-startup_started)
            yield
        except Exception as exc:
            if production:
                raise RuntimeError(f'Production resource initialization or lifespan failed: {type(exc).__name__}') from None
            raise
        finally:
            report_stop.set(); report_wake.set()
            if report_task is not None:
                await report_task
            try:
                if app.state.redis is not None:
                    await close_resource('Redis', app.state.redis.aclose)
            finally:
                try:
                    if client is not None:
                        await close_resource('HTTP client', client.aclose)
                finally:
                    eng.dispose()
    app=FastAPI(title='AI Gateway',version='1.0.0',lifespan=lifespan,
                docs_url=None if production else '/docs', redoc_url=None if production else '/redoc',
                openapi_url=None if production else '/openapi.json')
    app.state.session=Session
    def bearer(r):
        return bearer_token(r.headers)
    async def require_admin(r:Request):
        await abuse.authenticate(r,'admin',app.state.redis)
        if not secrets.compare_digest(bearer(r).encode('ascii'),admin.encode('utf-8')): raise HTTPException(401,'Administrator token required')
        await abuse.management(app.state.redis)
    def lookup_key(token):
        with Session.begin() as s:
            match=s.execute(select(Key,Application).join(Application,Application.id==Key.app_id).where(
                Key.digest==digest(token),Key.revoked==False,Application.enabled==True)).one_or_none()
            if match is None: raise HTTPException(401,'Invalid or revoked gateway key')
            k,a=match
            k.last_used=now(); return a
    async def require_key(r:Request):
        await abuse.authenticate(r,'client',app.state.redis)
        token=bearer(r)
        if not token: raise HTTPException(401,'Gateway key required')
        a=await db_work(lookup_key,token)
        r.state.gateway_app_id=a.id
        # Legacy optimisation uses both management analysis and inference.
        # Only chat itself is exempt from the separate management counter.
        if getattr(r.scope.get('route'),'path',None)!='/v1/chat/completions':
            await abuse.management(app.state.redis,a.id)
        return a
    app.add_middleware(APIBoundary)
    app.add_middleware(AdmissionGate,policy=policy)
    app.add_middleware(BrowserSecurity,production=production)
    app.add_middleware(RequestTelemetry)
    @app.exception_handler(HTTPException)
    async def handle(r,e):
        error={'message':str(e.detail),'type':'gateway_error','code':e.status_code}
        if getattr(e,'quota_scope',None):
            error['quota_scope']=e.quota_scope
            r.state.gateway_quota_scope=safe_quota_scope(e.quota_scope)
        abuse_scope=safe_abuse_scope(getattr(e,'abuse_scope',None))
        if abuse_scope:
            error['abuse_scope']=abuse_scope
            r.state.gateway_abuse_scope=abuse_scope
        return JSONResponse({'error':error},e.status_code,headers=e.headers)
    @app.exception_handler(RequestValidationError)
    async def validation_error(r,e):
        # Error locations can also contain caller-controlled dictionary keys.
        return JSONResponse({'error':{'message':'Invalid request body or parameters','type':'gateway_error','code':422}},422,headers={'Cache-Control':'no-store'})
    @app.exception_handler(SQLAlchemyError)
    async def database_error(r,e):
        log.warning('Database operation failed (%s)',type(e).__name__)
        return JSONResponse({'error':{'message':'Database unavailable','type':'gateway_error','code':503}},503,headers={'Cache-Control':'no-store'})
    @app.get('/health')
    def health(): return {'status':'ok','mode':'local-demo' if any(m.provider=='demo' for m in catalog.values()) else 'configured','models':len(catalog),'docs_enabled':not production}
    @app.get('/ready')
    def ready():
        try:
            with Session() as s: s.execute(text('SELECT 1')); s.execute(select(Application.id).limit(1))
        except Exception: raise HTTPException(503,'Database unavailable')
        return {'status':'ready'}
    @app.get('/v1/models')
    def list_models(a=Depends(require_key)):
        p=json.loads(a.policy); return {'object':'list','data':[{'id':m.alias,'object':'model','owned_by':m.provider} for m in catalog.values() if (not p or m.alias in p)]}
    def audit(s,action,target): s.add(Audit(action=action,target=target))
    def check_policy(policy):
        if len(set(policy))!=len(policy) or any(x not in catalog for x in policy): raise HTTPException(400,'Policy contains unknown or duplicate models')
    @app.get('/admin/apps',dependencies=[Depends(require_admin)])
    def get_apps():
        with Session() as s: return [{**row(a,APP_FIELDS),'policy':json.loads(a.policy)} for a in s.scalars(select(Application).order_by(Application.created)).all()]
    @app.post('/admin/apps',dependencies=[Depends(require_admin)],status_code=201)
    def add_app(p:AppIn):
        check_policy(p.policy)
        try:
            with Session.begin() as s:
                a=Application(**p.model_dump(exclude={'policy'}),policy=canonical(p.policy)); s.add(a); s.flush(); audit(s,'application.create',a.id); return row(a,APP_FIELDS)
        except IntegrityError: raise HTTPException(409,'Application name exists')
    @app.patch('/admin/apps/{app_id}',dependencies=[Depends(require_admin)])
    def patch_app(app_id:str,p:AppPatch):
        with Session.begin() as s:
            a=s.get(Application,app_id)
            if not a: raise HTTPException(404,'Application not found')
            for k,v in p.model_dump(exclude_none=True).items():
                if k=='policy': check_policy(v); v=canonical(v)
                setattr(a,k,v)
            if p.daily_tokens is not None or p.monthly_tokens is not None:
                bn.evaluate(s,a.id)
            audit(s,'application.update',a.id); return {**row(a,APP_FIELDS),'policy':json.loads(a.policy)}
    def new_key(s,a):
        secret='gw_'+secrets.token_urlsafe(32); k=Key(app_id=a.id,digest=digest(secret),prefix=secret[:12]); s.add(k); s.flush(); audit(s,'key.create',k.id); return {**row(k,KEY_FIELDS),'key':secret}
    @app.get('/admin/keys',dependencies=[Depends(require_admin)])
    def keys():
        with Session() as s: return [row(k,KEY_FIELDS) for k in s.scalars(select(Key).order_by(Key.created.desc())).all()]
    @app.post('/admin/apps/{app_id}/keys',dependencies=[Depends(require_admin)],status_code=201)
    def key_create(app_id:str):
        with Session.begin() as s:
            a=s.get(Application,app_id)
            if not a: raise HTTPException(404,'Application not found')
            return new_key(s,a)
    @app.post('/admin/keys/{key_id}/revoke',dependencies=[Depends(require_admin)])
    def revoke(key_id:str):
        with Session.begin() as s:
            k=s.get(Key,key_id)
            if not k: raise HTTPException(404,'Key not found')
            k.revoked=True; audit(s,'key.revoke',k.id); return {'revoked':True}
    @app.post('/admin/keys/{key_id}/rotate',dependencies=[Depends(require_admin)])
    def rotate(key_id:str):
        with Session.begin() as s:
            k=s.get(Key,key_id)
            if not k or k.revoked: raise HTTPException(404,'Active key not found')
            k.revoked=True; audit(s,'key.rotate',k.id); return new_key(s,s.get(Application,k.app_id))
    def counter_add(s,ident,amount,limit,scope='application_quota'):
        # One conditional upsert; a new counter must obey the same cap as an
        # existing counter. Keep the original counter ordering and transaction.
        if eng.dialect.name=='postgresql': from sqlalchemy.dialects.postgresql import insert
        else: from sqlalchemy.dialects.sqlite import insert
        if amount <= limit:
            # INSERT rowcount is not a portable success signal. The conditional
            # UPSERT returns a row only when it actually inserted or updated.
            stmt=insert(Counter.__table__).values(id=ident,value=amount).on_conflict_do_update(
                index_elements=['id'],set_={'value':Counter.value+amount},
                where=Counter.value<=limit-amount).returning(Counter.id)
            if s.execute(stmt).scalar_one_or_none() is not None: return
        error=HTTPException(429,'Quota exceeded: '+scope,headers={'Retry-After':'60'} if scope.endswith('_rpm') else None)
        error.quota_scope=scope
        raise error
    async def admit(a,amount=0,request=False,provider=None,rid=None,model=None):
        dt=datetime.now(timezone.utc)
        if request and app.state.redis:
            key='rpm:'+a.id+':'+dt.strftime('%Y%m%d%H%M')
            try:
                n=await app.state.redis.eval("local n=redis.call('INCR',KEYS[1]); if n==1 then redis.call('EXPIRE',KEYS[1],120) end; return n",1,key)
            except Exception: raise HTTPException(503,'Rate limiter unavailable')
            if n>a.rpm:
                error=HTTPException(429,'Request limit exceeded',headers={'Retry-After':'60'})
                error.quota_scope='application_rpm'
                raise error
        if not amount and (not request or app.state.redis): return None
        async with lock:
            return await db_work(admit_db,a,dt,amount,request,provider,rid,model)
    def admit_db(a,dt,amount,request,provider,rid,model):
        with Session.begin() as s:
            if request and not app.state.redis:
                counter_add(s,a.id+':rpm:'+dt.strftime('%Y%m%d%H%M'),1,a.rpm,'application_rpm')
            if amount:
                day=dt.strftime('%Y%m%d'); month=dt.strftime('%Y%m')
                app_day=a.id+':day:'+day; app_month=a.id+':month:'+month
                provider_day='provider:'+provider+':day:'+day
                counter_add(s,app_day,amount,a.daily_tokens,'application_daily_tokens')
                counter_add(s,app_month,amount,a.monthly_tokens,'application_monthly_tokens')
                counter_add(s,provider_day,amount,int(os.getenv(provider.upper()+'_DAILY_TOKEN_LIMIT','50000')),'provider_daily_tokens')
                counter_add(s,'provider:'+provider+':req:'+day,1,int(os.getenv(provider.upper()+'_DAILY_REQUEST_LIMIT','100')),'provider_daily_requests')
                counter_add(s,'provider:'+provider+':rpm:'+dt.strftime('%Y%m%d%H%M'),1,int(os.getenv(provider.upper()+'_RPM','10')),'provider_rpm')
                attempt=Attempt(id=uid(),request_id=rid,provider=provider,model=model,status='reserved',created=dt.isoformat(timespec='milliseconds'),
                                reserved_tokens=amount,app_accounted_tokens=amount,provider_accounted_tokens=amount)
                s.add(attempt)
                bn.evaluate(s,a.id,dt)
                return Reservation(attempt.id,amount,app_day,app_month,provider_day)
    def pick(a,p,task):
        allowed=json.loads(a.policy); candidates=[catalog[x] for x in (allowed or list(catalog)) if x in catalog]
        if p.model!='auto': candidates=[m for m in candidates if m.alias==p.model]
        elif task in {'simple','complex'} and not allowed: candidates.sort(key=lambda m:m.tier!=('cheap' if task=='simple' else 'reasoning'))
        # never auto-fallback from real models to simulated models
        if p.model=='auto' and any(m.provider!='demo' for m in candidates): candidates=[m for m in candidates if m.provider!='demo']
        candidates=[m for m in candidates if (not p.tools or m.tools) and (not p.response_format or m.json_output) and estimate_payload(p.model_dump(exclude_none=True))+p.max_tokens<=m.context]
        if not candidates: raise HTTPException(400,'No eligible model: check alias, policy, capabilities or context limit')
        return candidates
    def cooling(m):
        with Session() as s:
            h=s.get(Health,m.alias); return bool(h and h.until>time.time())
    def cool(m):
        with Session.begin() as s:
            if eng.dialect.name=='postgresql': from sqlalchemy.dialects.postgresql import insert
            else: from sqlalchemy.dialects.sqlite import insert
            until=time.time()+30
            s.execute(insert(Health).values(id=m.alias,until=until).on_conflict_do_update(index_elements=['id'],set_={'until':until}))
    def record(ticket,m,status,elapsed,u=None,reported=None):
        inp,out,est=u or (0,0,True)
        if m.provider=='demo': est=True
        cost=(inp*m.input_price+out*m.output_price)/1e6 if m.input_price is not None and m.output_price is not None else None
        total=trusted_total(reported) if m.provider in {'groq','gemini'} else None
        with Session.begin() as s:
            changed=settle(s,ticket,status=status,elapsed=elapsed,usage=(inp,out,est),cost=cost,
                   trusted_total=total,release_unused=os.getenv('RECONCILE_APP_TOKENS','1')=='1')
            if changed and total is not None and total>ticket.amount:
                bn.evaluate(s,ticket.app_day.split(':',1)[0],keys=[ticket.app_day,ticket.app_month])
    def finish(rid,status,start,model=None,cached=False,*,outcome=None,cache_state=None,first_output_ms=None,scope=None):
        with Session.begin() as s:
            changed=s.execute(update(RequestLog).where(RequestLog.id==rid).values(
                status=status,latency=round((time.perf_counter()-start)*1000,2),selected=model,cached=cached,
                outcome=outcome,cache_state=cache_state,first_output_ms=first_output_ms,quota_scope=scope))
            if changed.rowcount!=1: raise RuntimeError('Request telemetry record missing')
    def finish_failed(rid,start,model=None,**telemetry):
        # Never mask the original failure or cancellation if telemetry is unavailable.
        try: finish(rid,'failed',start,model,**telemetry)
        except Exception as e: log.warning('Failure telemetry unavailable (%s)',type(e).__name__)
    def resolve_db(app_id,prompt):
        with Session() as s: return resolve(s,app_id,prompt)
    def create_request_db(rid,app_id,p,cache_state,input_estimate,prompt_meta):
        with Session.begin() as s:
            fields=({'prompt_name':prompt_meta['name'],'prompt_version':prompt_meta['version'],
                     'prompt_template_sha256':prompt_meta['template_sha256']} if prompt_meta else {})
            rec=RequestLog(id=rid,app_id=app_id,requested=p.model,streamed=p.stream,cache_state=cache_state,max_output_tokens=p.max_tokens,estimated_input_tokens=input_estimate,
                           tools_requested=bool(p.tools),structured_output_requested=bool(p.response_format),**fields); s.add(rec); s.flush()
    def exact_db(cache_id,app_id,scope,primary):
        with Session() as s:
            return cs.unpack(s.get(Cache,cache_id),app_id,scope,primary,time.time(),exact_id=cache_id)
    def embedding_admit_db(plan):
        with Session.begin() as s:
            for key, amount, limit, quota_scope in plan:
                counter_add(s,key,amount,limit,quota_scope)
    def semantic_db(app_id,scope,primary,emb,guard):
        with Session() as s:
            if eng.dialect.name=='postgresql' and os.getenv('PGVECTOR_ENABLED')=='1':
                ids=s.execute(text('SELECT c.id FROM cache_entries c JOIN cache_vectors v ON v.id=c.id WHERE c.scope=:scope AND c.app_id=:app AND c.expires>:now AND vector_dims(v.embedding)=:dims ORDER BY v.embedding <=> CAST(:embedding AS vector) LIMIT 10'),{'scope':scope,'app':app_id,'now':time.time(),'dims':len(emb),'embedding':canonical(emb)}).scalars().all()
                entries=[s.get(Cache,i) for i in ids]
            else:
                entries=s.scalars(select(Cache).where(Cache.scope==scope,Cache.app_id==app_id,Cache.expires>time.time(),Cache.embedding!=None).limit(100)).all()
            for c in entries:
                result=cs.unpack(c,app_id,scope,primary,time.time(),guard=guard)
                if result is None: continue
                sim=cs.similarity(emb,c.embedding)
                if sim>=0.995: return result,sim
        return None
    def cache_write_db(app_id,cache_id,scope,packed,emb):
        with Session.begin() as s:
            current=s.scalar(select(Application).where(Application.id==app_id).with_for_update())
            existing=s.get(Cache,cache_id)
            if existing and (existing.app_id!=app_id or existing.scope!=scope):
                raise ValueError("Cache ownership mismatch")
            if current and current.enabled and current.cache:
                s.merge(Cache(id=cache_id,app_id=app_id,scope=scope,response=packed,embedding=canonical(emb) if emb else None,expires=time.time()+3600)); s.flush()
                if emb and eng.dialect.name=='postgresql' and os.getenv('PGVECTOR_ENABLED')=='1':
                    s.execute(text('INSERT INTO cache_vectors(id,embedding) VALUES (:id,CAST(:v AS vector)) ON CONFLICT(id) DO UPDATE SET embedding=excluded.embedding'),{'id':cache_id,'v':canonical(emb)})
    @app.post('/v1/chat/completions')
    async def chat(p:Chat,r:Request,a=Depends(require_key)):
        prompt_meta=None
        if p.prompt is not None:
            # Rate-limit registry lookups, and reject competing instruction roles.
            await admit(a,request=True)
            if len(p.messages)>=100 or any(m.role in {'system','developer'} for m in p.messages):
                raise HTTPException(400,'Managed prompts require room for one system message and no client system/developer messages')
            try:
                resolved=await db_work(resolve_db,a.id,p.prompt)
            except PromptError as e:
                raise HTTPException(400,str(e)) from None
            if resolved is None: raise HTTPException(404,'Prompt not found')
            rendered,prompt_meta=resolved
            p=p.model_copy(update={'messages':[Message(role='system',content=rendered),*p.messages],'prompt':None})
            candidates=pick(a,p,r.headers.get('x-task-type',''))
        else:
            candidates=pick(a,p,r.headers.get('x-task-type','')); await admit(a,request=True)
        payload=p.model_dump(exclude_none=True); start=time.perf_counter()
        input_estimate=estimate_payload(payload)
        cacheable=prompt_meta is None and cs.eligible(a,payload,r.headers)
        cache_state='miss' if cacheable else 'bypass'
        first_output_ms=None
        scope_code=None
        rid=r.state.gateway_request_id
        try:
            await db_work(create_request_db,rid,a.id,p,cache_state,input_estimate,prompt_meta)
        except asyncio.CancelledError:
            await db_work(finish_failed,rid,start,outcome='cancelled',cache_state=cache_state)
            raise
        # Managed instructions can carry sensitive variables. Never cache these requests.
        async def complete(status,model=None,cached=False,outcome=None):
            result=outcome or ('success' if status=='success' else 'internal_error')
            telemetry=dict(outcome=result,cache_state=cache_state,first_output_ms=first_output_ms,scope=scope_code)
            if status=='success': await db_work(finish,rid,status,start,model,cached,**telemetry)
            else: await db_work(finish_failed,rid,start,model,**telemetry)
            r.state.gateway_outcome=result
            r.state.gateway_quota_scope=scope_code
        scope,cache_id=cs.identity(a.id,payload,candidates,r.headers) if cacheable else (None,None)
        primary=candidates[0].alias; emb=None; guard=None
        try:
            if cacheable:
                try:
                    result=await db_work(exact_db,cache_id,a.id,scope,primary)
                    if result is not None:
                        cache_state='exact_hit'
                        await complete('success',primary,True)
                        return {**result,'gateway':{'request_id':rid,'cache_hit':True}}
                except Exception as e:
                    cache_state='lookup_error'
                    log.warning('Exact cache unavailable: %s', type(e).__name__)
                # Approximate reuse requires explicit server and request opt-in.
                if cs.semantic_allowed(payload,r.headers):
                    guard=cs.semantic_guard(p.messages[0].content)
                    try:

                        content = p.messages[0].content or ""
                        plan = reservation_plan(content)
                        # Commit before sending. All three counters roll back on rejection.
                        # Database failure also prevents the external embedding request.
                        async with lock:
                            await db_work(embedding_admit_db,plan)
                        embedding_model = os.environ["EMBEDDING_MODEL"]

                        resp = await app.state.http.post(
                            f"https://generativelanguage.googleapis.com/v1beta/models/{embedding_model}:embedContent",
                            headers={
                                "x-goog-api-key": os.environ["GEMINI_API_KEY"],
                                "Content-Type": "application/json"
                            },
                            json={
                                "model": f"models/{embedding_model}",
                                "content": {
                                    "parts": [
                                        {
                                            "text": content
                                        }
                                    ]
                                },
                                "taskType": "SEMANTIC_SIMILARITY",
                                "outputDimensionality": 768
                            },
                            timeout=10.0
                        )

                        resp.raise_for_status()
                        vector = resp.json()["embedding"]["values"]

                        if not cs.valid_vector(vector):
                            raise ValueError("Invalid embedding vector")

                        emb = vector
                        if emb:
                            match=await db_work(semantic_db,a.id,scope,primary,emb,guard)
                            if match is not None:
                                result,sim=match
                                cache_state='semantic_hit'
                                await complete('success',primary,True)
                                return {**result,'gateway':{'request_id':rid,'cache_hit':True,'semantic_similarity':sim}}

                    except EmbeddingBypass as e:
                        cache_state='semantic_bypass'
                        log.info('Semantic cache bypass (%s)', type(e).__name__)
                        emb = None
                    except HTTPException as e:
                        cache_state='semantic_bypass'
                        log.info('Semantic cache bypass: %s', safe_quota_scope(getattr(e, 'quota_scope', None)) or 'admission_failed')
                        emb = None
                    except Exception as e:
                        cache_state='semantic_error'
                        log.warning('Semantic cache unavailable: %s', type(e).__name__)
                        emb = None

        except asyncio.CancelledError:
            await complete('failed',outcome='cancelled')
            raise

        async def reserve(m): return await admit(a,input_estimate+p.max_tokens,provider=m.provider,rid=rid,model=m.alias)
        if p.stream:
            async def stream():
                nonlocal first_output_ms, scope_code
                sent=False; selected=None; success=False; outcome='stream_failed'
                try:
                    async with concurrent:
                        for m in candidates:
                            if await db_work(cooling,m): continue
                            selected=m.alias; t=time.perf_counter(); generated=0; reported=None; terminal=False; ticket=None
                            try:
                                ticket=await reserve(m)
                                loop=asyncio.get_running_loop(); deadline=loop.time()+STREAM_TIMEOUT_SECONDS
                                # Close the upstream iterator even on cancellation. The timeout
                                # context covers upstream reads, not a yield to the downstream client.
                                async with aclosing(app.state.adapters[m.provider].stream(m,payload)) as chunks:
                                    while True:
                                        try:
                                            if loop.time()>=deadline: raise TimeoutError
                                            async with asyncio.timeout_at(deadline):
                                                chunk=await anext(chunks)
                                        except StopAsyncIteration: break
                                        except TimeoutError: raise ProviderError(504,'upstream_timeout',True) from None
                                        sent=True; chunk['model']=m.alias
                                        choices=[c for c in chunk.get('choices',[]) if isinstance(c,dict)]
                                        terminal=terminal or any(c.get('finish_reason') is not None for c in choices)
                                        if terminal and chunk.get('usage'): reported=chunk['usage']
                                        produced=sum(generated_bytes(c.get('delta')) for c in choices)
                                        if produced and first_output_ms is None:
                                            first_output_ms=round((time.perf_counter()-start)*1000,2)
                                        generated+=produced
                                        yield 'data: '+canonical(chunk)+'\n\n'
                                if not terminal: raise ProviderError(502,'incomplete_stream',True)
                                u=usage({'usage':reported},payload,stream_bytes=generated); await db_work(record,ticket,m,'success',(time.perf_counter()-t)*1000,u,reported); await complete('success',selected); success=True; yield 'data: [DONE]\n\n'; break
                            except ProviderError as e:
                                await db_work(record,ticket,m,e.code,(time.perf_counter()-t)*1000)
                                if e.retryable: await db_work(cool,m)
                                outcome='stream_failed' if sent else ('provider_unavailable' if e.retryable else 'provider_rejected')
                                if sent or not e.retryable: yield 'data: '+canonical({'error':{'message':'Stream failed','code':e.code}})+'\n\n'; break
                            except HTTPException as e:
                                scope_code=safe_quota_scope(getattr(e,'quota_scope',None))
                                outcome='quota_rejected' if scope_code else 'internal_error'
                                yield 'data: '+canonical({'error':{'message':str(e.detail),'code':e.status_code,'quota_scope':getattr(e,'quota_scope',None)}})+'\n\n'; break
                        else:
                            outcome='provider_unavailable'
                            yield 'data: {"error":{"message":"No available provider"}}\n\n'
                except (asyncio.CancelledError, GeneratorExit):
                    outcome='cancelled'
                    raise
                except SQLAlchemyError as e:
                    outcome='database_unavailable'
                    log.warning('Streaming database operation failed (%s)',type(e).__name__)
                    yield 'data: '+canonical({'error':{'message':'Database unavailable','code':503}})+'\n\n'
                finally:
                    if not success: await complete('failed',selected,outcome=outcome)
            headers={'X-Request-ID':rid,'X-Accel-Buffering':'no'}
            if prompt_meta:
                headers.update({'X-Prompt-Version':str(prompt_meta['version']),'X-Prompt-Template-SHA256':prompt_meta['template_sha256']})
            return StreamingResponse(stream(),media_type='text/event-stream',headers=headers)
        try:
            async with concurrent:
                for m in candidates:
                    if await db_work(cooling,m): continue
                    ticket=await reserve(m); t=time.perf_counter()
                    try:
                        try:
                            async with asyncio.timeout(GENERATION_TIMEOUT_SECONDS):
                                d=await app.state.adapters[m.provider].generate(m,payload)
                        except TimeoutError:
                            raise ProviderError(504,'upstream_timeout',True) from None
                        u=usage(d,payload); d['model']=m.alias
                        reported=d.get('usage') if all(isinstance(c,dict) and c.get('finish_reason') is not None for c in d.get('choices',[])) else None
                        await db_work(record,ticket,m,'success',(time.perf_counter()-t)*1000,u,reported); await complete('success',m.alias)
                        if cacheable and m.alias==primary:
                            try:
                                packed=cs.pack(d,primary,guard if emb else None)
                                if packed is not None:
                                    await db_work(cache_write_db,a.id,cache_id,scope,packed,emb)
                            except Exception as e:
                                log.warning('Cache write skipped: %s',type(e).__name__)
                        return {**d,'gateway':{'request_id':rid,'cache_hit':False,'provider':m.provider,**({'prompt':prompt_meta} if prompt_meta else {})}}
                    except ProviderError as e:
                        await db_work(record,ticket,m,e.code,(time.perf_counter()-t)*1000)
                        if not e.retryable: raise HTTPException(400 if e.status in {400,404,422} else 502,'Provider rejected request: '+e.code)
                        await db_work(cool,m); await asyncio.sleep(0.05+secrets.randbelow(50)/1000)
                raise HTTPException(503,'No healthy eligible provider')
        except BaseException as e:
            scope_code=safe_quota_scope(getattr(e,'quota_scope',None))
            if isinstance(e,asyncio.CancelledError): outcome='cancelled'
            elif isinstance(e,SQLAlchemyError): outcome='database_unavailable'
            elif scope_code: outcome='quota_rejected'
            elif isinstance(e,HTTPException): outcome='provider_unavailable' if e.status_code==503 else 'provider_rejected'
            else: outcome='internal_error'
            await complete('failed',outcome=outcome); raise
    def summary(app_id=None):
        with Session() as s:
            q=select(RequestLog).where(RequestLog.created>=datetime.now(timezone.utc).strftime('%Y-%m-01'))
            if app_id: q=q.where(RequestLog.app_id==app_id)
            rs=s.scalars(q.order_by(RequestLog.created.desc()).limit(5000)).all(); ids=[x.id for x in rs]
            at=s.scalars(select(Attempt).where(Attempt.request_id.in_(ids))).all() if ids else []
            latency=sorted(x.latency for x in rs if x.status!='pending'); counts={}; series={}; apps={}
            for x in at:
                y=counts.setdefault(x.provider,{'provider':x.provider,'attempts':0,'failures':0,'unsettled_attempts':0,'tokens':0}); y['attempts']+=1;y['failures']+=x.status not in {'success','reserved'};y['unsettled_attempts']+=x.status=='reserved';y['tokens']+=x.input_tokens+x.output_tokens
                z=series.setdefault(x.created[:10],{'day':x.created[:10],'tokens':0,'requests':0}); z['tokens']+=x.input_tokens+x.output_tokens
            for x in rs:
                z=series.setdefault(x.created[:10],{'day':x.created[:10],'tokens':0,'requests':0}); z['requests']+=1; apps[x.app_id]=apps.get(x.app_id,0)+1
            totals={};
            for x in at: totals[x.request_id]=totals.get(x.request_id,0)+1
            return {'requests':len(rs),'success':sum(x.status=='success' for x in rs),'failed':sum(x.status=='failed' for x in rs),'pending':sum(x.status=='pending' for x in rs),'input_tokens':sum(x.input_tokens for x in at),'output_tokens':sum(x.output_tokens for x in at),'estimated_attempts':sum(x.estimated for x in at),'cost_usd_known':sum(x.cost or 0 for x in at),'cost_unknown_attempts':sum(x.cost is None for x in at),'p95_ms':latency[max(0,math.ceil(len(latency)*.95)-1)] if latency else 0,'avg_ms':round(statistics.mean(latency),1) if latency else 0,'fallbacks':sum(v>1 for v in totals.values()),'cache_hits':sum(x.cached for x in rs),'providers':list(counts.values()),'series':sorted(series.values(),key=lambda x:x['day']),'applications':apps,'scope':'current UTC month, most recent 5000 requests'}
    @app.get('/v1/usage')
    def my_usage(a=Depends(require_key)): return summary(a.id)
    def telemetry_records(s, records):
        ids=[x.id for x in records]; attempts={i:[] for i in ids}
        if ids:
            for x in s.scalars(select(Attempt).where(Attempt.request_id.in_(ids)).order_by(Attempt.created,Attempt.id)):
                attempts[x.request_id].append(row(x,ATT_FIELDS))
        return [{**row(x,REQ_FIELDS),'attempts':attempts[x.id]} for x in records]
    @app.get('/v1/analytics/usage')
    def my_analytics(start:date|None=None,end:date|None=None,days:int|None=Query(None,ge=1,le=31),compare:bool=True,a=Depends(require_key)):
        try:
            first,last=period(start,end,days)
            with Session() as s:
                return build_usage(s,a,first,last,compare)
        except AnalyticsError as e:
            raise HTTPException(400,str(e)) from None
    @app.get('/v1/recommendations')
    def my_recommendations(start:date|None=None,end:date|None=None,days:int|None=Query(None,ge=1,le=31),a=Depends(require_key)):
        try:
            first,last=period(start,end,days)
            with Session() as s:
                return recommend(build_usage(s,a,first,last,False),cache_enabled=a.cache)
        except AnalyticsError as e:
            raise HTTPException(400,str(e)) from None
    @app.get('/v1/reports/settings')
    def report_settings(a=Depends(require_key)):
        with Session() as s: return cr.settings(s,a.id)
    @app.put('/v1/reports/settings')
    def set_report_settings(p:cr.SettingsInput,a=Depends(require_key)):
        with Session.begin() as s: result=cr.save_settings(s,a.id,p)
        if hasattr(app.state,'report_loop'):
            app.state.report_loop.call_soon_threadsafe(app.state.report_wake.set)
        return result
    @app.post('/v1/reports/generate')
    def generate_report(start:date|None=None,end:date|None=None,days:int|None=Query(None,ge=1,le=31),a=Depends(require_key)):
        try:
            first,last=period(start,end,days)
            with Session.begin() as s:
                cr.lock_history(s,a.id)
                return cr.detail(cr.create_report(s,a,first,last))
        except AnalyticsError as e: raise HTTPException(400,str(e)) from None
    @app.get('/v1/reports')
    def report_history(limit:int=Query(20,ge=1,le=60),a=Depends(require_key)):
        with Session() as s:
            records=s.scalars(select(ClientReport).options(load_only(ClientReport.id,ClientReport.source,ClientReport.period_start,ClientReport.period_end,ClientReport.scheduled_for,ClientReport.created)).where(ClientReport.app_id==a.id).order_by(ClientReport.created.desc(),ClientReport.id.desc()).limit(limit)).all()
            return {'records':[cr.metadata(x) for x in records],'history_limit':cr.MAX_REPORTS}
    @app.get('/v1/reports/{report_id}')
    def report_detail(report_id:str,a=Depends(require_key)):
        with Session() as s:
            x=s.scalar(select(ClientReport).where(ClientReport.id==report_id,ClientReport.app_id==a.id))
            if x is None: raise HTTPException(404,'Report not found')
            return cr.detail(x)
    @app.delete('/v1/reports/{report_id}')
    def delete_report(report_id:str,a=Depends(require_key)):
        with Session.begin() as s:
            cr.lock_history(s,a.id)
            x=s.scalar(select(ClientReport).where(ClientReport.id==report_id,ClientReport.app_id==a.id))
            if x is None: raise HTTPException(404,'Report not found')
            s.delete(x)
            return {'deleted':True}
    @app.get('/v1/notifications/settings')
    def notification_settings(a=Depends(require_key)):
        with Session() as s: return bn.settings(s,a.id)
    @app.put('/v1/notifications/settings')
    def set_notification_settings(p:bn.SettingsInput,a=Depends(require_key)):
        with Session.begin() as s:
            result=bn.save_settings(s,a.id,p)
            bn.evaluate(s,a.id)
            return result
    @app.get('/v1/notifications')
    def notifications(limit:int=Query(20,ge=1,le=100),unread_only:bool=False,a=Depends(require_key)):
        with Session() as s:
            q=select(BudgetNotification).where(BudgetNotification.app_id==a.id)
            if unread_only: q=q.where(BudgetNotification.read==False)
            records=s.scalars(q.order_by(BudgetNotification.created.desc(),BudgetNotification.id.desc()).limit(limit)).all()
            return {'records':[bn.serialize(n) for n in records],'window_timezone':'UTC',
                    'note':'Warnings use accounted quota, including reservations, not actual provider usage.'}
    @app.patch('/v1/notifications/{notification_id}/read')
    def mark_notification_read(notification_id:str,a=Depends(require_key)):
        with Session.begin() as s:
            n=s.scalar(select(BudgetNotification).where(BudgetNotification.id==notification_id,BudgetNotification.app_id==a.id))
            if n is None: raise HTTPException(404,'Notification not found')
            n.read=True
            return bn.serialize(n)
    @app.get('/v1/telemetry')
    def my_telemetry(limit:int=Query(20,ge=1,le=100),a=Depends(require_key)):
        with Session() as s:
            records=s.scalars(select(RequestLog).where(RequestLog.app_id==a.id).order_by(RequestLog.created.desc(),RequestLog.id.desc()).limit(limit)).all()
            return {'schema_version':1,'scope':'recent persisted requests after initial admission; pre-admission rejections are log-only',
                    'quota_snapshot':quota_snapshot(s,a),'records':telemetry_records(s,records)}
    @app.get('/v1/telemetry/{request_id}')
    def my_request_telemetry(request_id:str,a=Depends(require_key)):
        if len(request_id)!=32: raise HTTPException(404,'Request not found')
        with Session() as s:
            rec=s.scalar(select(RequestLog).where(RequestLog.id==request_id,RequestLog.app_id==a.id))
            if rec is None: raise HTTPException(404,'Request not found')
            return telemetry_records(s,[rec])[0]
    @app.post('/v1/optimisation')
    async def optimisation(r:Request,a=Depends(require_key)):
        data=await db_work(summary,a.id)
        context={k:data[k] for k in ['requests','input_tokens','output_tokens','p95_ms','fallbacks','cache_hits','estimated_attempts','cost_unknown_attempts']}
        p=Chat(model='auto',messages=[Message(role='system',content='Act as a token efficiency advisor. Use only the provided aggregate telemetry. Identify possible optimisations, explain uncertainty, and recommend experiments. Never claim measured savings or ask for secrets.'),Message(role='user',content=canonical(context))],max_tokens=512)
        return await chat(p,r,a)
    @app.get('/admin/summary',dependencies=[Depends(require_admin)])
    def stats(): return summary()
    @app.get('/admin/requests',dependencies=[Depends(require_admin)])
    def requests(limit:int=100):
        with Session() as s:
            rs=s.scalars(select(RequestLog).order_by(RequestLog.created.desc()).limit(min(200,max(1,limit)))).all()
            return [{**row(x,REQ_FIELDS),'attempts':[row(y,ATT_FIELDS) for y in s.scalars(select(Attempt).where(Attempt.request_id==x.id).order_by(Attempt.created)).all()]} for x in rs]
    @app.get('/admin/models',dependencies=[Depends(require_admin)])
    def admin_models(): return [{**vars(m),'cooldown':cooling(m)} for m in catalog.values()]
    @app.get('/admin/audit',dependencies=[Depends(require_admin)])
    def audits():
        with Session() as s:return [row(x,'id action target created') for x in s.scalars(select(Audit).order_by(Audit.created.desc()).limit(100)).all()]
    @app.get('/admin/prompts',dependencies=[Depends(require_admin)])
    def prompts():
        with Session() as s:return [row(x,'id app_id name version template created') for x in s.scalars(select(Prompt).order_by(Prompt.created.desc()).limit(100)).all()]
    @app.post('/admin/prompts',dependencies=[Depends(require_admin)])
    def create_prompt(p:PromptIn):
        try: variables_required(p.template)
        except PromptError as e: raise HTTPException(400,str(e)) from None
        try:
            with Session.begin() as s:
                if not s.get(Application,p.app_id): raise HTTPException(404,'Application not found')
                version=(s.scalar(select(func.max(Prompt.version)).where(Prompt.app_id==p.app_id,Prompt.name==p.name)) or 0)+1
                x=Prompt(**p.model_dump(),version=version);s.add(x);s.flush();audit(s,'prompt.version',x.id);return row(x,'id app_id name version template created')
        except IntegrityError: raise HTTPException(409,'Concurrent prompt update; retry')
    @app.get('/v1/prompts/{name}/latest')
    def latest_prompt(name:str,a=Depends(require_key)):
        with Session() as s:
            x=find_prompt(s,a.id,name,'latest')
            if not x: raise HTTPException(404,'Prompt not found')
            return row(x,'name version template')
    @app.get('/v1/prompts/{name}/{version}')
    def get_prompt(name:str,version:int,a=Depends(require_key)):
        with Session() as s:
            x=s.scalar(select(Prompt).where(Prompt.app_id==a.id,Prompt.name==name,Prompt.version==version))
            if not x: raise HTTPException(404,'Prompt not found')
            return row(x,'name version template')
    @app.get('/admin/advice',dependencies=[Depends(require_admin)])
    def advice():
        d=summary(); total=d['input_tokens']+d['output_tokens']; items=[]
        if d['requests'] and d['input_tokens']/d['requests']>1000: items.append('Input usage exceeds 1,000 tokens per request on average; inspect repeated context and benchmark trimming.')
        if d['fallbacks']: items.append('Fallback observed; review provider reliability and retry budget.')
        if d['estimated_attempts']: items.append('Some token figures are estimates; compare with provider-reported usage.')
        return {'observations':items or ['Insufficient evidence for optimisation recommendations.'], 'total_tokens':total,'method':'deterministic telemetry rules; no LLM calls'}
    @app.get('/admin/routing-advice', dependencies=[Depends(require_admin)])
    def routing_advice():
        allowed = {alias for alias, model in catalog.items() if model.provider != 'demo'}
        with Session() as s:
            records = s.scalars(select(Evaluation).where(Evaluation.model.in_(allowed)).order_by(Evaluation.created.desc()).limit(100)).all()
            rows = [row(x, 'id model created result') for x in records]
        return build_advice(rows, allowed)
    @app.get('/admin/evaluations',dependencies=[Depends(require_admin)])
    def evals():
        with Session() as s:return [{**row(x,'id model created'),'result':json.loads(x.result)} for x in s.scalars(select(Evaluation).order_by(Evaluation.created.desc()).limit(50)).all()]
    @app.post('/admin/evaluations',dependencies=[Depends(require_admin)])
    async def run_eval(p:EvalIn):
        m=catalog.get(p.model)
        if not m or m.provider!='demo': raise HTTPException(400,'UI evaluation uses deterministic demo only; use live benchmark script with configured application quota')
        tests=[]
        for name,fmt in [('text',None),('json',{'type':'json_object'})]:
            t=time.perf_counter(); d=await app.state.adapters[m.provider].generate(m,{'messages':[{'role':'user','content':'Return a test response'}],'response_format':fmt}); c=d['choices'][0]['message']['content']; ok=bool(c)
            if fmt:
                try: ok=isinstance(json.loads(c),dict)
                except ValueError: ok=False
            tests.append({'case':name,'pass':ok,'latency_ms':round((time.perf_counter()-t)*1000,2)})
        result={'tests':tests,'passed':sum(x['pass'] for x in tests),'total':len(tests),'note':'Deterministic adapter smoke evaluation; not real model quality.'}
        def save_evaluation():
            with Session.begin() as s:
                x=Evaluation(model=m.alias,result=canonical(result));s.add(x);s.flush();return {'id':x.id,'result':result}
        return await db_work(save_evaluation)
    @app.get('/metrics',dependencies=[Depends(require_admin)])
    def metrics():
        d=summary(); return Response('\n'.join(f'# TYPE gateway_{k} gauge\ngateway_{k} {d[k]}' for k in ['requests','success','failed','input_tokens','output_tokens','p95_ms','fallbacks','cache_hits'])+'\n',media_type='text/plain')
    static=Path(__file__).resolve().parent.parent/'static'
    app.mount('/static',StaticFiles(directory=static),name='static')
    @app.get('/',include_in_schema=False)
    def index(): return FileResponse(static/'index.html')
    @app.get('/client',include_in_schema=False)
    def client_portal(): return FileResponse(static/'client.html',headers={'Cache-Control':'no-store'})
    return app
app=create_app()
