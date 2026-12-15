import asyncio
import threading
import time
import pytest
from sqlalchemy import text
from scripts.performance_diagnostics import (error_category, response_category, sql_operation,
    sample_loop_lag, failure_counts)
from scripts.cloud_performance_probe import Metrics, RedisProbe, OfflineRedis, measured_engine


def test_http_categories_are_allowlisted():
    assert response_category(503, {'error': {'message': 'Rate limiter unavailable'}}) == 'rate_limiter_unavailable'
    assert response_category(503, {'error': {'message': 'Database unavailable'}}) == 'database_unavailable'
    assert response_category(503, {'error': {'message': 'secret DSN'}}) == 'unclassified_http_error'
    assert response_category(200, None) == 'invalid_success_response'
    assert response_category(503, {'error': {'message': []}}) == 'unclassified_http_error'
    assert failure_counts([{'valid': True}, {'valid': False, 'category': 'database_unavailable'}]) == {'database_unavailable': 1}


def test_exception_and_sql_redaction():
    class SecretClass(Exception): pass
    assert error_category(SecretClass('private')) == 'other_error'
    assert error_category(TimeoutError('private')) == 'TimeoutError'
    assert sql_operation(' SELECT password FROM secret_table') == 'SELECT'
    assert sql_operation('secret_token') == 'OTHER'


def test_redis_failure_count_and_exact_cleanup():
    class Failing(OfflineRedis):
        async def eval(self, *args):
            await super().eval(*args)
            raise TimeoutError('secret connection string')
    async def exercise():
        stats = Metrics(); raw = Failing(); tenant = 'a'*32
        probe = RedisProbe(raw, 'b'*32, stats, {tenant})
        with pytest.raises(TimeoutError):
            await probe.eval('script', 1, 'rpm:'+tenant+':202612131400')
        snapshot = stats.snapshot()
        assert snapshot['diagnostic_counts']['redis_errors'] == {'TimeoutError': 1}
        assert snapshot['redis_eval_ms']['samples'] == 1
        assert 'secret' not in str(snapshot)
        assert await probe.cleanup()
    asyncio.run(exercise())


def test_loop_lag_detects_blocking_and_resets():
    async def exercise():
        stats = Metrics()
        task = asyncio.create_task(sample_loop_lag(stats, .005))
        try:
            await asyncio.sleep(.001)
            time.sleep(.05)
            await asyncio.sleep(.015)
            snapshot = stats.snapshot()
            assert snapshot['event_loop_lag_ms']['p99'] >= 25
            assert stats.loop_thread == threading.get_ident()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        stats.reset()
        assert stats.snapshot()['event_loop_lag_ms']['samples'] == 0
    asyncio.run(exercise())


def test_database_timing_split_and_error(tmp_path):
    stats = Metrics(); stats.loop_thread = threading.get_ident()
    engine = measured_engine('sqlite:///'+str(tmp_path/'test.db'), stats)
    try:
        with engine.begin() as conn:
            conn.execute(text('SELECT 1'))
        with pytest.raises(Exception):
            with engine.begin() as conn:
                conn.execute(text('SELECT * FROM nonexistent_private_table'))
        snapshot = stats.snapshot()
        assert snapshot['sql_cursor_execution_ms_event_loop']['samples'] == 1
        assert snapshot['sql_cursor_execution_ms_other_thread']['samples'] == 0
        assert snapshot['diagnostic_counts']['sql_operations'] == {'SELECT': 1}
        assert snapshot['diagnostic_counts']['sql_errors'] == {'OperationalError': 1}
        assert 'nonexistent_private_table' not in str(snapshot)
    finally:
        engine.dispose()


def test_other_thread_timing():
    stats = Metrics(); stats.loop_thread = threading.get_ident()
    worker = threading.Thread(target=lambda: stats.db_timing('driver_commit_ms', time.perf_counter()))
    worker.start(); worker.join()
    s = stats.snapshot()
    assert s['driver_commit_ms_other_thread']['samples'] == 1
    assert s['driver_commit_ms_event_loop']['samples'] == 0
