from scripts.performance_probe import percentile, summarize


def test_nearest_rank():
    assert percentile([9, 1, 3, 5], .5)==3
    assert percentile([9, 1, 3, 5], .95)==9
    assert percentile([], .99) is None


def test_success_only_latency_and_throughput():
    result=summarize([{'ms':10,'status':200,'valid':True},
                      {'ms':20,'status':200,'valid':True},
                      {'ms':1000,'status':429,'valid':False}],2)
    assert result['successful']==2
    assert result['invalid_or_failed']==1
    assert result['successful_requests_per_second']==1
    assert result['latency_ms']=={'mean':15,'p50':10,'p95':20,'p99':20}
    assert result['status_counts']=={'200':2,'429':1}


def test_no_successful_samples():
    result=summarize([{'ms':10,'status':200,'valid':False},
                      {'ms':20,'status':'client_error','valid':False}],1)
    assert result['successful']==0
    assert result['invalid_or_failed']==2
    assert result['successful_requests_per_second']==0
    assert all(x is None for x in result['latency_ms'].values())


def test_cli_rejects_unsafe_bounds(monkeypatch):
    import pytest
    from scripts.performance_probe import main
    for args in [['--samples','41'],['--concurrency','9'],['--delay-ms','251']]:
        monkeypatch.setattr('sys.argv',['probe',*args])
        with pytest.raises(SystemExit) as e: main()
        assert e.value.code==2
