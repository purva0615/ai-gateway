"""Bounded, offline HTTP performance probe. Never loads .env or calls an LLM."""
import argparse
import asyncio
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import secrets
import socket
import threading
import time
import tempfile
import platform


def percentile(values, p):
    return round(sorted(values)[max(0, math.ceil(len(values)*p)-1)], 2) if values else None


def summarize(rows, elapsed):
    ok = [r['ms'] for r in rows if r['status']==200 and r['valid']]
    return {'requests':len(rows),'successful':len(ok),'status_counts':dict(Counter(str(r['status']) for r in rows)),
            'elapsed_seconds':round(elapsed,4),'successful_requests_per_second':round(len(ok)/elapsed,2),
            'latency_ms':{'mean':round(sum(ok)/len(ok),2) if ok else None,
                          **{f'p{p}':percentile(ok,p/100) for p in (50,95,99)}},
            'invalid_or_failed':len(rows)-len(ok)}


def memory():
    # Peak RSS / working set for the whole process, including HTTP client.
    try:
        if os.name=='nt':
            import ctypes
            from ctypes import wintypes
            class Counters(ctypes.Structure):
                _fields_=[('cb',wintypes.DWORD),('PageFaultCount',wintypes.DWORD)]+[(k,ctypes.c_size_t) for k in ('PeakWorkingSetSize','WorkingSetSize','QuotaPeakPagedPoolUsage','QuotaPagedPoolUsage','QuotaPeakNonPagedPoolUsage','QuotaNonPagedPoolUsage','PagefileUsage','PeakPagefileUsage')]
            kernel=ctypes.WinDLL('kernel32'); psapi=ctypes.WinDLL('psapi')
            kernel.GetCurrentProcess.restype=wintypes.HANDLE
            psapi.GetProcessMemoryInfo.argtypes=[wintypes.HANDLE,ctypes.POINTER(Counters),wintypes.DWORD]
            c=Counters(); c.cb=ctypes.sizeof(c)
            if not psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(),ctypes.byref(c),c.cb): return None
            return round(c.PeakWorkingSetSize/1048576,2)
        import resource
        n=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(n/(1048576 if platform.system()=='Darwin' else 1024),2)
    except (OSError, AttributeError, ImportError): return None


def run(samples, concurrency, delay_ms):
    import sys
    if "gateway.main" in sys.modules:
        raise RuntimeError("Run this probe in a fresh Python process")
    if not 4<=samples<=40 or not 1<=concurrency<=8 or not 0<=delay_ms<=250:
        raise ValueError("Probe settings outside safe bounds")
    import httpx
    import uvicorn
    from sqlalchemy import event
    with tempfile.TemporaryDirectory(prefix='gateway-perf-') as d:
        # Explicitly replace inherited live settings before importing Gateway.
        os.environ.update({'DATA_DIR':d,'DATABASE_URL':'sqlite:///'+str(Path(d)/'unused.db'),
            'ADMIN_TOKEN':secrets.token_urlsafe(40),'APP_ENV':'development','ABUSE_DISTRIBUTED':'0','MODELS_JSON':'[]',
            'SEMANTIC_CACHE':'0','SEMANTIC_CACHE_REUSE':'0','EMBEDDING_FREE_CONFIRMED':'0',
            'PGVECTOR_ENABLED':'0','REPORT_SCHEDULER_ENABLED':'0','SIMULATE_GROQ_FAILURE':'0',
            'DEMO_RPM':'120','DEMO_DAILY_REQUEST_LIMIT':'120','DEMO_DAILY_TOKEN_LIMIT':'100000'})
        for key in ('REDIS_URL','GROQ_API_KEY','GEMINI_API_KEY','OPENAI_API_KEY','CONCURRENCY_DATABASE_URL'):
            os.environ.pop(key,None)
        from gateway.main import create_app
        from gateway.config import Model
        from gateway.providers import Demo
        class Delayed(Demo):
            async def generate(self,m,p):
                await asyncio.sleep(delay_ms/1000)
                return await super().generate(m,p)
            async def stream(self,m,p):
                if p['messages'][-1]['content']=='disconnect-probe':
                    yield {'choices':[{'delta':{'content':'start'},'finish_reason':None}]}
                    await asyncio.sleep(10)
                    yield {'choices':[{'delta':{},'finish_reason':'stop'}]}
                else:
                    async for chunk in super().stream(m,p): yield chunk
        app=create_app('sqlite:///'+str(Path(d)/'probe.db'),registry={'demo-primary':Model('demo-primary','demo','demo-primary',free_confirmed=True)},provider_override={'demo':Delayed()})
        pool={'checkouts':0,'active':0,'peak_active':0}; lock=threading.Lock()
        engine=app.state.session.kw['bind']
        @event.listens_for(engine,'checkout')
        def checkout(*_):
            with lock:
                pool['checkouts']+=1;pool['active']+=1;pool['peak_active']=max(pool['peak_active'],pool['active'])
        @event.listens_for(engine,'checkin')
        def checkin(*_):
            with lock: pool['active']-=1
        sock=socket.socket();sock.bind(('127.0.0.1',0)); port=sock.getsockname()[1];sock.listen(128)
        server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,log_level='warning',access_log=False,timeout_graceful_shutdown=5))
        thread=threading.Thread(target=server.run,kwargs={'sockets':[sock]},daemon=True);thread.start()
        base=f'http://127.0.0.1:{port}'
        admin={'Authorization':'Bearer '+os.environ['ADMIN_TOKEN']}
        def create(client,name,limit):
            a=client.post('/admin/apps',headers=admin,json={'name':name,'rpm':120,'daily_tokens':limit,'monthly_tokens':100000,'policy':['demo-primary'],'cache':False});a.raise_for_status()
            r=client.post('/admin/apps/'+a.json()['id']+'/keys',headers=admin);r.raise_for_status()
            return {'Authorization':'Bearer '+r.json()['key']}
        def payload(content='performance-probe',stream=False):
            return {'model':'demo-primary','messages':[{'role':'user','content':content}],'max_tokens':64,'temperature':0,'stream':stream}
        try:
            with httpx.Client(base_url=base,trust_env=False,timeout=15,limits=httpx.Limits(max_connections=16,max_keepalive_connections=16)) as client:
                deadline=time.monotonic()+15
                while not server.started:
                    if not thread.is_alive() or time.monotonic()>deadline: raise RuntimeError('Local server startup failed')
                    time.sleep(.05)
                client.get('/ready').raise_for_status()
                h=create(client,'performance-test',100000); q=create(client,'quota-test',1)
                def send(_):
                    t=time.perf_counter()
                    try:
                        r=client.post('/v1/chat/completions',headers=h,json=payload());valid=r.status_code==200 and r.json().get('demo') is True
                        return {'status':r.status_code,'valid':valid,'ms':(time.perf_counter()-t)*1000}
                    except (httpx.HTTPError,ValueError): return {'status':'client_error','valid':False,'ms':(time.perf_counter()-t)*1000}
                warm=[send(i) for i in range(2)]
                if not all(r['valid'] for r in warm): raise RuntimeError('Warmup failed')
                phases={}
                for label,workers in [('sequential',1),('concurrent',concurrency)]:
                    cpu=time.process_time(); t=time.perf_counter()
                    with ThreadPoolExecutor(max_workers=workers) as ex: rows=list(ex.map(send,range(samples)))
                    elapsed=time.perf_counter()-t
                    phases[label]={**summarize(rows,elapsed),'concurrency':workers,'process_cpu_seconds':round(time.process_time()-cpu,4)}
                r=client.post('/v1/chat/completions',headers=q,json=payload())
                quota_ok=r.status_code==429 and r.json().get('error',{}).get('quota_scope')=='application_daily_tokens'
                t=time.perf_counter(); first=None; done=False
                with client.stream('POST','/v1/chat/completions',headers=h,json=payload(stream=True)) as r:
                    r.raise_for_status()
                    for line in r.iter_lines():
                        if line.startswith('data:') and first is None: first=(time.perf_counter()-t)*1000
                        if line=='data: [DONE]': done=True
                stream={'done':done,'first_sse_ms':round(first,2) if first is not None else None,'elapsed_ms':round((time.perf_counter()-t)*1000,2)}
                # Close a real TCP HTTP response while the upstream iterator is sleeping.
                with client.stream('POST','/v1/chat/completions',headers=h,json=payload('disconnect-probe',True)) as r:
                    r.raise_for_status(); rid=r.headers['x-request-id']
                    received=next((line for line in r.iter_lines() if line.startswith('data:')),None)
                deadline=time.monotonic()+6; rec={}
                while time.monotonic()<deadline:
                    rr=client.get('/v1/telemetry/'+rid,headers=h);rr.raise_for_status();rec=rr.json()
                    if rec.get('outcome')=='cancelled':break
                    time.sleep(.15)
                attempts=rec.get('attempts',[])
                retained=bool(attempts) and all(a['app_accounted_tokens']==a['reserved_tokens'] and a['trusted_total_tokens'] is None for a in attempts)
                disconnect={'first_chunk_received':bool(received),'outcome':rec.get('outcome'),'status':rec.get('status'),'reservation_retained':retained,'passed':bool(received) and rec.get('outcome')=='cancelled' and rec.get('status')=='failed' and retained}
                recovery=send(0)['valid']
                result={'schema_version':1,'generated_utc':datetime.now(timezone.utc).isoformat(),'environment':{'platform':platform.system(),'python':platform.python_version(),'database':'temporary SQLite WAL','transport':'loopback TCP HTTP','provider':'demo','artificial_provider_delay_ms':delay_ms,'redis':False,'abuse_limiter':'local only; distributed limiter not measured'},'phases':phases,'quota_rejection_passed':quota_ok,'stream':stream,'disconnect':disconnect,'post_disconnect_recovery_passed':recovery,'pool':dict(pool),'peak_process_memory_mib':memory(),'external_llm_calls':0}
                result['passed']=all(x['invalid_or_failed']==0 for x in phases.values()) and quota_ok and done and disconnect['passed'] and recovery
                return result
        finally:
            server.should_exit=True;thread.join(15);sock.close()
            if thread.is_alive(): raise RuntimeError('Local server did not stop')


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--samples',type=int,default=12);p.add_argument('--concurrency',type=int,default=4);p.add_argument('--delay-ms',type=int,default=50);p.add_argument('--output',type=Path,default=Path('performance_report.json'));a=p.parse_args()
    if not 4<=a.samples<=40 or not 1<=a.concurrency<=8 or not 0<=a.delay_ms<=250:p.error('Bounds: samples 4..40, concurrency 1..8, delay 0..250 ms')
    result=run(a.samples,a.concurrency,a.delay_ms);a.output.write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8');print(json.dumps(result,indent=2));return 0 if result['passed'] else 1

if __name__=='__main__': raise SystemExit(main())
