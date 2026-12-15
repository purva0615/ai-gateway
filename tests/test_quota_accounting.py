"""Offline accounting tests. No external database, Redis or model calls."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import os

os.environ.setdefault('ADMIN_TOKEN', 'test-admin-token-0000000000000000000000')
os.environ.setdefault('DATA_DIR', 'data')

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from gateway.config import Model
from gateway.db import Application, Attempt, Counter, RequestLog, Base, connect
from gateway.main import create_app
from gateway.providers import ProviderError, estimate_payload, generated_bytes, trusted_total, usage
from gateway.quota import Reservation, settle

ADMIN = {'Authorization': 'Bearer ' + os.environ['ADMIN_TOKEN']}
URL = '/v1/chat/completions'
PAYLOAD = {'messages': [{'role': 'user', 'content': 'hello'}], 'max_tokens': 256}


class FakeProvider:
    def __init__(self):
        self.report = {'prompt_tokens': 20, 'completion_tokens': 10, 'total_tokens': 30}
        self.fail = False
        self.stream_fail = False
        self.early_usage = False
        self.calls = 0

    async def generate(self, model, payload):
        self.calls += 1
        if self.fail:
            raise ProviderError(503, 'fake_failure', True)
        return {'choices': [{'message': {'role': 'assistant', 'content': 'hello'},
                             'finish_reason': 'stop'}], 'usage': self.report}

    async def stream(self, model, payload):
        self.calls += 1
        first = {'id': 'metadata' * 100, 'choices': [{'delta': {'content': 'abc'}, 'finish_reason': None}]}
        if self.early_usage:
            first['usage'] = self.report
        yield first
        if self.stream_fail:
            raise ProviderError(502, 'fake_stream_failure', True)
        yield {'choices': [{'delta': {'reasoning': 'def'}, 'finish_reason': None}]}
        last = {'choices': [{'delta': {}, 'finish_reason': 'stop'}]}
        if not self.early_usage:
            last['usage'] = self.report
        yield last


@pytest.fixture
def setup(tmp_path, monkeypatch):
    for name in ('REDIS_URL', 'DATABASE_URL', 'MODELS_JSON'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('APP_ENV', 'development')
    monkeypatch.setenv('SEMANTIC_CACHE', '0')
    monkeypatch.setenv('RECONCILE_APP_TOKENS', '1')
    monkeypatch.setenv('GROQ_DAILY_TOKEN_LIMIT', '20000')
    monkeypatch.setenv('GROQ_DAILY_REQUEST_LIMIT', '100')
    monkeypatch.setenv('GROQ_RPM', '100')
    fake = FakeProvider()
    registry = {'fake': Model('fake', 'groq', 'fake-model', tools=True, json_output=True)}
    app = create_app('sqlite:///' + str(tmp_path / 'quota.db'), registry=registry,
                     provider_override={'groq': fake})
    with TestClient(app) as client:
        a = client.post('/admin/apps', headers=ADMIN, json={'name': 'QuotaTest', 'rpm': 100}).json()
        key = client.post('/admin/apps/' + a['id'] + '/keys', headers=ADMIN).json()['key']
        yield client, app.state.session, fake, a['id'], {'Authorization': 'Bearer ' + key}


def values(session_factory, app_id):
    with session_factory() as s:
        rows = {c.id: c.value for c in s.scalars(select(Counter))}
        def total(prefix):
            return sum(v for k, v in rows.items() if k.startswith(prefix))
        return (total(app_id + ':day:'), total(app_id + ':month:'),
                total('provider:groq:day:'), total('provider:groq:req:'))


def reservation_amount(payload=PAYLOAD):
    return estimate_payload(payload) + payload['max_tokens']


def test_success_releases_app_only(setup):
    c, S, fake, aid, h = setup
    assert c.post(URL, headers=h, json=PAYLOAD).status_code == 200
    assert values(S, aid) == (30, 30, reservation_amount(), 1)
    with S() as s:
        attempt = s.scalar(select(Attempt))
        assert (attempt.status, attempt.input_tokens, attempt.output_tokens, attempt.estimated) == ('success', 20, 10, False)


def test_disabled_reconciliation(setup, monkeypatch):
    c, S, fake, aid, h = setup
    monkeypatch.setenv('RECONCILE_APP_TOKENS', '0')
    assert c.post(URL, headers=h, json=PAYLOAD).status_code == 200
    amount = reservation_amount()
    assert values(S, aid) == (amount, amount, amount, 1)


@pytest.mark.parametrize('report', [None, {'prompt_tokens': 20, 'completion_tokens': 10},
    {'prompt_tokens': 20, 'completion_tokens': 10, 'total_tokens': 1},
    {'prompt_tokens': True, 'completion_tokens': 10, 'total_tokens': 11}])
def test_untrusted_usage_not_refunded(setup, report):
    c, S, fake, aid, h = setup
    fake.report = report
    assert c.post(URL, headers=h, json=PAYLOAD).status_code == 200
    amount = reservation_amount()
    assert values(S, aid) == (amount, amount, amount, 1)


def test_actual_overage_charged(setup):
    c, S, fake, aid, h = setup
    amount = reservation_amount() + 100
    fake.report = {'prompt_tokens': amount - 10, 'completion_tokens': 10, 'total_tokens': amount}
    assert c.post(URL, headers=h, json=PAYLOAD).status_code == 200
    assert values(S, aid) == (amount, amount, amount, 1)


def test_extra_reported_tokens_count_for_quota(setup):
    c, S, fake, aid, h = setup
    fake.report = {'prompt_tokens': 20, 'completion_tokens': 10, 'total_tokens': 40}
    assert c.post(URL, headers=h, json=PAYLOAD).status_code == 200
    assert values(S, aid) == (40, 40, reservation_amount(), 1)


def test_failed_provider_keeps_reservation(setup):
    c, S, fake, aid, h = setup
    fake.fail = True
    assert c.post(URL, headers=h, json=PAYLOAD).status_code == 503
    amount = reservation_amount()
    assert values(S, aid) == (amount, amount, amount, 1)


def test_daily_rejection_is_atomic(setup):
    c, S, fake, aid, h = setup
    assert c.patch('/admin/apps/' + aid, headers=ADMIN, json={'daily_tokens': 10}).status_code == 200
    response = c.post(URL, headers=h, json=PAYLOAD)
    assert response.status_code == 429
    assert response.json()['error']['quota_scope'] == 'application_daily_tokens'
    assert fake.calls == 0
    assert values(S, aid) == (0, 0, 0, 0)
    with S() as s:
        assert not s.scalars(select(Attempt)).all()


def test_provider_rejection_rolls_back_app(setup, monkeypatch):
    c, S, fake, aid, h = setup
    monkeypatch.setenv('GROQ_DAILY_REQUEST_LIMIT', '0')
    response = c.post(URL, headers=h, json=PAYLOAD)
    assert response.status_code == 429
    assert response.json()['error']['quota_scope'] == 'provider_daily_requests'
    assert fake.calls == 0
    assert values(S, aid) == (0, 0, 0, 0)


def test_cache_hit_does_not_reserve_again(setup):
    c, S, fake, aid, h = setup
    c.patch('/admin/apps/' + aid, headers=ADMIN, json={'cache': True})
    h = {**h, 'X-Cache-Public': 'true'}
    assert not c.post(URL, headers=h, json=PAYLOAD).json()['gateway']['cache_hit']
    assert c.post(URL, headers=h, json=PAYLOAD).json()['gateway']['cache_hit']
    assert fake.calls == 1
    assert values(S, aid) == (30, 30, reservation_amount(), 1)


def test_stream_final_usage_reconciles(setup):
    c, S, fake, aid, h = setup
    assert '[DONE]' in c.post(URL, headers=h, json={**PAYLOAD, 'stream': True}).text
    assert values(S, aid) == (30, 30, reservation_amount(), 1)


def test_stream_without_final_usage_estimates_generated_only(setup):
    c, S, fake, aid, h = setup
    fake.report = None
    assert '[DONE]' in c.post(URL, headers=h, json={**PAYLOAD, 'stream': True}).text
    amount = reservation_amount()
    assert values(S, aid) == (amount, amount, amount, 1)
    with S() as s:
        a = s.scalar(select(Attempt))
        assert a.estimated and a.output_tokens == 2  # six bytes, not the long metadata ID


def test_stream_early_usage_not_refunded(setup):
    c, S, fake, aid, h = setup
    fake.early_usage = True
    assert '[DONE]' in c.post(URL, headers=h, json={**PAYLOAD, 'stream': True}).text
    amount = reservation_amount()
    assert values(S, aid) == (amount, amount, amount, 1)


def test_interrupted_stream_keeps_reservation(setup):
    c, S, fake, aid, h = setup
    fake.stream_fail = True
    body = c.post(URL, headers=h, json={**PAYLOAD, 'stream': True}).text
    assert 'Stream failed' in body and '[DONE]' not in body
    amount = reservation_amount()
    assert values(S, aid) == (amount, amount, amount, 1)


def test_concurrent_duplicate_settlement_and_original_windows(tmp_path):
    engine, S = connect('sqlite:///' + str(tmp_path / 'settle.db'))
    Base.metadata.create_all(engine)
    ticket = Reservation('attempt', 100, 'app:day:20261231', 'app:month:202612', 'provider:groq:day:20261231')
    with S.begin() as s:
        s.add(Application(id='app', name='Test'))
        s.flush()
        s.add(RequestLog(id='request', app_id='app', requested='fake'))
        s.flush()
        s.add(Attempt(id='attempt', request_id='request', provider='groq', model='fake', status='reserved'))
        for key in (ticket.app_day, ticket.app_month, ticket.provider_day):
            s.add(Counter(id=key, value=100))
        s.add(Counter(id='app:day:20270101', value=50))
    def worker(_):
        with S.begin() as s:
            return settle(s, ticket, status='success', elapsed=10, usage=(20, 10, False),
                          cost=None, trusted_total=30, release_unused=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(worker, range(2))) == [False, True]
    with S() as s:
        assert s.get(Counter, ticket.app_day).value == 30
        assert s.get(Counter, ticket.app_month).value == 30
        assert s.get(Counter, ticket.provider_day).value == 100
        assert s.get(Counter, 'app:day:20270101').value == 50
    engine.dispose()


def test_estimate_includes_tool_schema_and_generated_args():
    assert estimate_payload({**PAYLOAD, 'tools': [{'function': {'name': 'demo', 'description': 'x'*100}}]}) > estimate_payload(PAYLOAD)
    assert generated_bytes({'tool_calls': [{'id': 'metadata', 'function': {'name': 'foo', 'arguments': '{}'}}]}) == 5
    assert trusted_total({'prompt_tokens': 5, 'completion_tokens': 2, 'total_tokens': 7}) == 7


def test_monthly_rejection_rolls_back_daily(setup):
    c, S, fake, aid, h = setup
    c.patch('/admin/apps/' + aid, headers=ADMIN, json={'monthly_tokens': 10})
    r = c.post(URL, headers=h, json=PAYLOAD)
    assert r.status_code == 429 and r.json()['error']['quota_scope'] == 'application_monthly_tokens'
    assert fake.calls == 0 and values(S, aid) == (0, 0, 0, 0)


def test_provider_token_limit_remains_conservative(setup, monkeypatch):
    c, S, fake, aid, h = setup
    amount = reservation_amount()
    monkeypatch.setenv('GROQ_DAILY_TOKEN_LIMIT', str(amount))
    assert c.post(URL, headers=h, json=PAYLOAD).status_code == 200
    r = c.post(URL, headers=h, json=PAYLOAD)
    assert r.status_code == 429 and r.json()['error']['quota_scope'] == 'provider_daily_tokens'
    assert fake.calls == 1 and values(S, aid) == (30, 30, amount, 1)


def test_provider_rpm_remains_enforced(setup, monkeypatch):
    c, S, fake, aid, h = setup
    # Set zero to force rejection independently of the clock boundary.
    monkeypatch.setenv('GROQ_RPM', '0')
    r = c.post(URL, headers=h, json=PAYLOAD)
    assert r.status_code == 429 and r.json()['error']['quota_scope'] == 'provider_rpm'
    assert r.headers['retry-after'] == '60'
    assert fake.calls == 0 and values(S, aid) == (0, 0, 0, 0)


def test_settlement_rolls_back_when_counter_missing(tmp_path):
    engine, S = connect('sqlite:///' + str(tmp_path / 'missing.db'))
    Base.metadata.create_all(engine)
    ticket = Reservation('attempt', 100, 'app:day:20261231', 'app:month:202612', 'provider:groq:day:20261231')
    with S.begin() as s:
        s.add(Application(id='app', name='Test'))
        s.flush()
        s.add(RequestLog(id='request', app_id='app', requested='fake'))
        s.flush()
        s.add(Attempt(id='attempt', request_id='request', provider='groq', model='fake', status='reserved'))
        s.add(Counter(id=ticket.app_day, value=100))
        s.add(Counter(id=ticket.provider_day, value=100))
    with pytest.raises(RuntimeError), S.begin() as s:
        settle(s, ticket, status='success', elapsed=10, usage=(20, 10, False),
               cost=None, trusted_total=30, release_unused=True)
    with S() as s:
        assert s.get(Attempt, 'attempt').status == 'reserved'
        assert s.get(Counter, ticket.app_day).value == 100
    engine.dispose()
