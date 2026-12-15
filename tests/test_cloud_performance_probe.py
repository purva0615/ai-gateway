import asyncio
import pytest
from sqlalchemy import text
from scripts.cloud_performance_probe import (postgres_url, redis_url, Metrics, measured_engine,
    RedisProbe, OfflineRedis, distribution, MAX_EVALS)


def test_direct_neon_url():
    u=postgres_url('postgresql://user:fake@ep-test.ap-southeast-1.aws.neon.tech/db?sslmode=require&channel_binding=require')
    assert u.drivername=='postgresql+psycopg'
    assert u.query['sslmode']=='require'


@pytest.mark.parametrize('url', [None, 'sqlite:///db',
    'postgresql://u:p@ep-test-pooler.aws.neon.tech/db?sslmode=require',
    'postgresql://u:p@ep-test.aws.neon.tech/db?sslmode=disable',
    'postgresql://u:p@ep-test.aws.neon.tech/db?sslmode=require&options=-csearch_path=public',
    'postgresql://u:p@example.org/db?sslmode=require'])
def test_database_guard(url):
    with pytest.raises(ValueError): postgres_url(url)


def test_redis_guard():
    url='rediss://default:fake@redis-test.upstash.io:6379'
    assert redis_url(url)==url
    for invalid in [None, url.replace('rediss','redis'), url.replace('upstash.io','example.org'), url+'/1',url+'?ssl_cert_reqs=none']:
        with pytest.raises(ValueError): redis_url(invalid)


def test_redis_namespace_and_exact_cleanup():
    async def exercise():
        raw=OfflineRedis(); stats=Metrics(); tenant='a'*32
        key='rpm:'+tenant+':202612131400'; raw.values[key]=100
        p=RedisProbe(raw,'b'*32,stats,{tenant})
        assert await p.eval('script',1,key)==1
        assert await p.eval('script',1,key)==2
        with pytest.raises(RuntimeError): await p.eval('script',1,'rpm:'+'c'*32+':202612131400')
        assert stats.snapshot()['redis_eval_ms']['samples']==2
        assert await p.cleanup()
        assert raw.values=={key:100}
    asyncio.run(exercise())


def test_redis_call_bound():
    async def exercise():
        p=RedisProbe(OfflineRedis(),'b'*32,Metrics(),{'a'*32})
        key='rpm:'+'a'*32+':202612131400'
        for _ in range(MAX_EVALS): await p.eval('script',1,key)
        with pytest.raises(RuntimeError): await p.eval('script',1,key)
    asyncio.run(exercise())


def test_measured_engine_and_phase_reset(tmp_path):
    stats=Metrics(); e=measured_engine('sqlite:///'+str(tmp_path/'db.sqlite'),stats)
    try:
        with e.begin() as conn:
            conn.execute(text('SELECT 1'))
            with pytest.raises(RuntimeError): stats.reset()
        s=stats.snapshot()
        assert s['pool']=={'checkouts':1,'peak_active':1,'active_at_end':0}
        assert all(s[k]['samples']==1 for k in ('pool_acquisition_ms','transaction_until_end_requested_ms','sql_cursor_execution_ms'))
        stats.reset(); assert stats.snapshot()['pool']['checkouts']==0
        assert distribution([])['p95'] is None
    finally: e.dispose()


def test_schema_identifier_guard():
    with pytest.raises(ValueError): measured_engine('sqlite://',Metrics(),'public')


def test_cloud_requires_confirmation(monkeypatch):
    from scripts.cloud_performance_probe import main
    monkeypatch.setattr('sys.argv',['probe','--cloud'])
    with pytest.raises(SystemExit) as e: main()
    assert e.value.code==2
