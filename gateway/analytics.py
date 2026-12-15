"""Bounded, tenant-scoped deterministic analytics over persisted telemetry."""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
import math
from sqlalchemy import select
from .db import RequestLog, Attempt
from .telemetry import quota_snapshot

MAX_REQUESTS = 5000
MAX_ATTEMPTS = 20000
MAX_DAYS = 31

class AnalyticsError(ValueError):
    pass


def period(start=None, end=None, days=None, today=None):
    today = today or datetime.now(timezone.utc).date()
    if days is not None and not 1 <= days <= MAX_DAYS:
        raise AnalyticsError('days must be between 1 and 31')
    if start is None and end is None:
        end = today + timedelta(days=1)
        start = end - timedelta(days=days if days is not None else 7)
    elif start is None or end is None or days is not None:
        raise AnalyticsError('Supply both start and end, or days, not both')
    if not 1 <= (end-start).days <= MAX_DAYS or end > today+timedelta(days=1) or start.toordinal() <= (end-start).days:
        raise AnalyticsError('Use a range of 1 to 31 UTC days ending no later than tomorrow')
    return start, end


def latency(values):
    xs = sorted(x for x in values if x is not None and math.isfinite(x) and x >= 0)
    def p(q):
        return round(xs[math.ceil(q*len(xs))-1],2) if xs else None
    return {'samples':len(xs),'avg_ms':round(sum(xs)/len(xs),2) if xs else None,
            'p50_ms':p(.5),'p95_ms':p(.95),'p99_ms':p(.99)}


def measured(rows, field):
    vals = [getattr(x,field) for x in rows if getattr(x,field) is not None]
    return {'total':sum(vals) if vals else None,'known':len(vals),'unknown':len(rows)-len(vals)}


def attempt_metrics(rows):
    success = [a for a in rows if a.status=='success']
    groups = {'demo': [a for a in success if a.provider=='demo'],
              'reported': [a for a in success if a.provider!='demo' and not a.estimated],
              'estimated': [a for a in success if a.provider!='demo' and a.estimated]}
    tokens = {k:{'attempts':len(v),'input_tokens':sum(a.input_tokens for a in v),
                 'output_tokens':sum(a.output_tokens for a in v)} for k,v in groups.items()}
    accounting = {f:measured(rows,f) for f in ('reserved_tokens','app_accounted_tokens','provider_accounted_tokens','trusted_total_tokens')}
    comparable = [a for a in rows if a.reserved_tokens is not None and a.app_accounted_tokens is not None]
    accounting['released_tokens']={'total':sum(max(0,a.reserved_tokens-a.app_accounted_tokens) for a in comparable) if comparable else None,'known':len(comparable),'unknown':len(rows)-len(comparable)}
    accounting['overage_tokens']={'total':sum(max(0,a.app_accounted_tokens-a.reserved_tokens) for a in comparable) if comparable else None,'known':len(comparable),'unknown':len(rows)-len(comparable)}
    accounting['unsettled_attempts']=sum(a.status=='reserved' for a in rows)
    uncertain=[a for a in rows if a.trusted_total_tokens is None]
    accounting['accounted_without_trusted_total']=measured(uncertain,'app_accounted_tokens')
    costs=[a.cost for a in rows if a.provider!='demo' and a.status=='success' and a.cost is not None and math.isfinite(a.cost) and a.cost>=0]
    return {'attempts':len(rows),'statuses':dict(Counter(a.status for a in rows)),
            'tokens':tokens,'accounting':accounting,'successful_attempt_latency':latency(a.latency for a in success),
            'configured_price_estimate_usd':{'total':round(sum(costs),10) if costs else None,'known':len(costs),'unknown':sum(a.provider!='demo' and a.status=='success' for a in rows)-len(costs)}}


def request_metrics(rows, attempts_by_id):
    done=[r for r in rows if r.status in ('success','failed')]
    good=[r for r in done if r.status=='success']
    lookup=[r for r in rows if r.cache_state is not None and r.cache_state!='bypass']
    return {'requests':len(rows),'statuses':dict(Counter(r.status for r in rows)),
            'successful_requests':len(good),'successful_cached_requests':sum(r.cached for r in good),
            'successful_non_cached_requests':sum(not r.cached for r in good),
            'outcomes':dict(Counter(r.outcome or 'unknown' for r in rows)),
            'quota_scopes':dict(Counter(r.quota_scope for r in rows if r.quota_scope)),
            'success_rate':len(good)/len(done) if done else None,
            'success_rate_denominator':len(done),'successful_latency':latency(r.latency for r in good),
            'first_output_latency':latency(r.first_output_ms for r in good if r.streamed is True),
            'streamed_requests':sum(r.streamed is True for r in rows),
            'tools_requested':sum(r.tools_requested is True for r in rows),
            'structured_output_requested':sum(r.structured_output_requested is True for r in rows),
            'coverage':{f:sum(getattr(r,f) is not None for r in rows) for f in ('outcome','streamed','tools_requested','structured_output_requested','cache_state','max_output_tokens','estimated_input_tokens')},
            'cache_hits':sum(r.cached for r in rows),'cache_states':dict(Counter(r.cache_state or 'unknown' for r in rows)),
            'known_non_bypass_cache_requests':len(lookup),'known_non_bypass_cache_hit_rate':sum(r.cached for r in lookup)/len(lookup) if lookup else None,
            'multi_attempt_requests':sum(len(attempts_by_id[r.id])>1 for r in rows),
            'cross_model_attempt_requests':sum(len({a.model for a in attempts_by_id[r.id]})>1 for r in rows)}


def collect(session, app_id, start, end):
    # DB timestamps are canonical UTC strings. Compare date prefixes using
    # inclusive/exclusive lexical bounds (no database-specific date functions).
    condition=(RequestLog.app_id==app_id, RequestLog.created>=start.isoformat(), RequestLog.created<end.isoformat())
    rows=session.scalars(select(RequestLog).where(*condition).order_by(RequestLog.created,RequestLog.id).limit(MAX_REQUESTS+1)).all()
    if len(rows)>MAX_REQUESTS: raise AnalyticsError('Too many requests; narrow the date range')
    # Only attempts belonging to the selected tenant and exact selected rows.
    ids=[r.id for r in rows]; attempts=[]
    for offset in range(0,len(ids),500):
        remaining=MAX_ATTEMPTS-len(attempts)
        attempts.extend(session.scalars(select(Attempt).where(Attempt.request_id.in_(ids[offset:offset+500])).limit(remaining+1)).all())
        if len(attempts)>MAX_ATTEMPTS: raise AnalyticsError('Too many attempts; narrow the date range')
    by_id=defaultdict(list)
    for a in attempts: by_id[a.request_id].append(a)
    return rows,attempts,by_id


def summarize(rows,attempts,by_id):
    # Keep request status counts separate from provider attempt status counts.
    metrics=attempt_metrics(attempts)
    metrics['attempt_statuses']=metrics.pop('statuses')
    return {**request_metrics(rows,by_id),**metrics}


def build_usage(session, app, start, end, compare=True):
    rows,attempts,by_id=collect(session,app.id,start,end)
    total=summarize(rows,attempts,by_id)
    days=defaultdict(list); models=defaultdict(list); prompts=defaultdict(list); providers=defaultdict(list)
    for r in rows:
        days[r.created[:10]].append(r)
        if r.prompt_name is not None: prompts[(r.prompt_name,r.prompt_version,r.prompt_template_sha256)].append(r)
    for a in attempts:
        models[(a.provider,a.model)].append(a); providers[a.provider].append(a)
    def summarize_requests(rs): return summarize(rs,[a for r in rs for a in by_id[r.id]],by_id)
    daily=[]
    for i in range((end-start).days):
        d=(start+timedelta(days=i)).isoformat(); daily.append({'date':d,**summarize_requests(days[d])})
    previous=None
    if compare:
        prev_start=start-(end-start)
        pr,pa,pb=collect(session,app.id,prev_start,start)
        old=summarize(pr,pa,pb)
        previous={'start':prev_start.isoformat(),'end_exclusive':start.isoformat(),'summary':old,
                  'request_count_change':total['requests']-old['requests'],
                  'success_rate_change_percentage_points':round((total['success_rate']-old['success_rate'])*100,4) if total['success_rate'] is not None and old['success_rate'] is not None else None}
    return {'schema_version':1,'app_id':app.id,'period':{'start':start.isoformat(),'end_exclusive':end.isoformat(),'timezone':'UTC'},
            'generated_at_utc':datetime.now(timezone.utc).isoformat(), 'summary':total,'daily':daily,
            'models':[{'provider':p,'model':m,**attempt_metrics(v)} for (p,m),v in sorted(models.items())],
            'providers':[{'provider':p,**attempt_metrics(v)} for p,v in sorted(providers.items())],
            'prompts':[{'name':k[0],'version':k[1],'template_sha256':k[2],**summarize_requests(v)} for k,v in sorted(prompts.items(),key=lambda item:str(item[0]))],
            'previous_period':previous,'quota_snapshot':quota_snapshot(session,app),
            'limitations':['Persisted admitted requests only; earlier rejections and transport events are log-only.',
                           'Attempts attributed to parent request UTC creation date, not reservation or settlement date.',
                           'Successful attempt tokens separate demo, reported and estimated; failed attempt consumption unknown.',
                           'Historical missing fields remain unknown; accounting totals are known subtotals, not quota counter balances.',
                           'Configured price estimates are not actual billed costs; cache hits do not quantify token savings.',
                           'Success rate excludes pending requests; latency percentiles use nearest rank and successful samples only.',
                           'Cache hit rate uses known non-bypass cache states, including lookup errors.',
                           'Live reads and quota snapshot may change during collection; current UTC day may be partial.',
                           'Previous period is equal calendar-day length, not necessarily equal elapsed time or workload.']}
