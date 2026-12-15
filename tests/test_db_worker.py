"""Offline tests for database offloading, bounded concurrency and cancellation."""
import asyncio
import threading
import time

import anyio
import httpx
import pytest
from sqlalchemy import event

from gateway.db_worker import DBWorker


@pytest.mark.asyncio
async def test_worker_limit_and_off_loop():
    worker = DBWorker(3)
    loop_thread = threading.get_ident()
    lock = threading.Lock()
    active = peak = 0
    started = threading.Event()
    release = threading.Event()

    def work(i):
        nonlocal active, peak
        assert threading.get_ident() != loop_thread
        with lock:
            active += 1
            peak = max(peak, active)
            if active == 3:
                started.set()
        try:
            assert release.wait(5)
            return i
        finally:
            with lock:
                active -= 1

    tasks = [asyncio.create_task(worker(work, i)) for i in range(8)]
    try:
        async with asyncio.timeout(3):
            while not started.is_set():
                await asyncio.sleep(.005)
        assert peak == 3
        assert not any(t.done() for t in tasks)
    finally:
        release.set()
        results = await asyncio.gather(*tasks)
    assert results == list(range(8))
    assert peak == 3 and active == 0


@pytest.mark.asyncio
async def test_native_cancellation_drains_worker_before_releasing_lock():
    worker = DBWorker(1)
    entered = threading.Event()
    release = threading.Event()
    committed = threading.Event()
    lock = asyncio.Lock()

    def transaction():
        entered.set()
        assert release.wait(5)
        committed.set()

    async def reserve():
        async with lock:
            await worker(transaction)

    task = asyncio.create_task(reserve())
    try:
        async with asyncio.timeout(3):
            while not entered.is_set():
                await asyncio.sleep(.005)
        task.cancel()
        await asyncio.sleep(.02)
        assert not task.done()
        assert lock.locked()
        assert not committed.is_set()
        task.cancel()  # repeated cancellation must not release the lock early
        await asyncio.sleep(.02)
        assert lock.locked() and not task.done()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert committed.is_set() and not lock.locked()
    assert await worker(lambda: 42) == 42


@pytest.mark.asyncio
async def test_anyio_scope_cancellation_preserves_transaction_and_cleanup():
    worker = DBWorker(1)
    entered = threading.Event()
    release = threading.Event()
    completed = threading.Event()
    cleanup = threading.Event()
    scope_ready = asyncio.Event()
    scope = None

    def transaction():
        entered.set()
        assert release.wait(5)
        completed.set()

    async def request():
        nonlocal scope
        with anyio.CancelScope() as scope:
            scope_ready.set()
            try:
                await worker(transaction)
                await anyio.sleep(0)
            finally:
                await worker(cleanup.set)

    task = asyncio.create_task(request())
    try:
        await scope_ready.wait()
        async with asyncio.timeout(3):
            while not entered.is_set():
                await asyncio.sleep(.005)
        scope.cancel()
        await asyncio.sleep(.02)
        assert not task.done() and not completed.is_set()
    finally:
        release.set()
        await task
    assert completed.is_set() and cleanup.is_set()


@pytest.mark.asyncio
async def test_worker_propagates_failure_and_remains_usable():
    worker = DBWorker(1)
    def fail():
        raise ValueError('test-only')
    with pytest.raises(ValueError, match='test-only'):
        await worker(fail)
    assert await worker(lambda: 'ok') == 'ok'


@pytest.mark.asyncio
@pytest.mark.parametrize('stream', [False, True])
async def test_inference_database_io_is_off_loop(tmp_path, monkeypatch, stream):
    from gateway.main import create_app
    from gateway.config import Model
    for key in ('DATABASE_URL', 'REDIS_URL', 'MODELS_JSON'):
        monkeypatch.delenv(key, raising=False)
    for key, value in {'ADMIN_TOKEN':'test-admin-token-0000000000000000000000',
                       'APP_ENV':'development','REPORT_SCHEDULER_ENABLED':'0',
                       'SEMANTIC_CACHE':'0','SEMANTIC_CACHE_REUSE':'0',
                       'EMBEDDING_FREE_CONFIRMED':'0','SIMULATE_GROQ_FAILURE':'0'}.items():
        monkeypatch.setenv(key,value)
    app = create_app('sqlite:///'+str(tmp_path/'offloop.db'),
                     registry={'demo-primary':Model('demo-primary','demo','demo-primary',free_confirmed=True)})
    loop_thread = threading.get_ident()
    sql_threads = []
    query_entered = threading.Event()
    release = threading.Event()
    engine = app.state.session.kw['bind']
    admin = {'Authorization':'Bearer test-admin-token-0000000000000000000000'}

    def observe(conn, cursor, statement, parameters, context, executemany):
        sql_threads.append(threading.get_ident())
        # Block the first inference SQL operation. The event loop must remain
        # able to serve a health request while that worker is blocked.
        if not query_entered.is_set():
            query_entered.set()
            assert release.wait(5)
        time.sleep(.002)

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
            a = (await client.post('/admin/apps',headers=admin,json={'name':'offloop','policy':['demo-primary']})).json()
            k = (await client.post('/admin/apps/'+a['id']+'/keys',headers=admin)).json()
            h = {'Authorization':'Bearer '+k['key']}
            event.listen(engine,'before_cursor_execute',observe)
            task = asyncio.create_task(client.post('/v1/chat/completions',headers=h,json={
                'model':'demo-primary','messages':[{'role':'user','content':'test'}],
                'max_tokens':32,'stream':stream}))
            try:
                async with asyncio.timeout(3):
                    while not query_entered.is_set():
                        await asyncio.sleep(.005)
                    health = await client.get('/health')
                    assert health.status_code == 200 and not task.done()
            finally:
                release.set()
                response = await task
                event.remove(engine,'before_cursor_execute',observe)
            assert response.status_code == 200
            assert len(sql_threads)>10 and loop_thread not in sql_threads
            if stream:
                assert 'data: [DONE]' in response.text
            else:
                assert response.json()['gateway']['provider']=='demo'
            telemetry = (await client.get('/v1/telemetry?limit=1',headers=h)).json()['records'][0]
            assert telemetry['status']=='success' and telemetry['streamed']==stream
            assert telemetry['attempts'][0]['app_accounted_tokens']>0
