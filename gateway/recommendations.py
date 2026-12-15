"""Deterministic, advisory-only recommendations over tenant-scoped analytics."""
from datetime import datetime, timezone

MIN_REPORTED_ATTEMPTS = 20
MIN_LATENCY_SAMPLES = 20


def recommend(usage, *, cache_enabled=False):
    s = usage['summary']
    items = []
    def add(code, title, evidence, action, limitation, confidence='limited'):
        items.append(dict(code=code, title=title, evidence=evidence, action=action,
                          limitation=limitation, confidence=confidence))
    for window in ('day', 'month'):
        q = usage['quota_snapshot'][window]
        if q['limit'] > 0 and q['accounted_tokens'] / q['limit'] >= .8:
            add('quota_'+window, 'Review current '+window+' quota pressure',
                {'accounted_tokens':q['accounted_tokens'],'limit':q['limit'],
                 'utilisation_pct':round(100*q['accounted_tokens']/q['limit'],2)},
                'Reduce optional requests or defer work until the quota resets; inspect reservation and usage patterns.',
                'Current snapshot, not historical consumption or a forecast; includes conservative reservations.', 'observed')
    t = s['tokens']['reported']; n=t['attempts']; total=t['input_tokens']+t['output_tokens']
    if n < MIN_REPORTED_ATTEMPTS:
        add('insufficient_real_usage','Collect representative real-provider evidence',
            {'reported_attempts':n,'minimum_heuristic_samples':MIN_REPORTED_ATTEMPTS,'demo_attempts':s['tokens']['demo']['attempts']},
            'Use existing permitted workloads and labelled evaluation cases; do not spend extra quota merely to reach the threshold.',
            'Demo and estimated usage do not establish actual model efficiency.')
    elif total > 0:
        if t['output_tokens']/total >= .7:
            add('output_review','Experiment with concise responses',
                {'reported_attempts':n,'output_share_pct':round(100*t['output_tokens']/total,2)},
                'Benchmark concise instructions and smaller output limits on matched tasks; check reasoning, truncation, tool calls and answer quality.',
                'Output share alone does not establish waste; no savings estimate or automatic limit change.')
        if t['input_tokens']/n >= 1000:
            add('context_review','Review repeated input context',
                {'reported_attempts':n,'mean_input_tokens':round(t['input_tokens']/n,2)},
                'Compare context trimming or retrieval of relevant passages against the same tasks and quality checks.',
                'Aggregate input size does not identify redundant or unnecessary content.')
    if s['cache_hits']:
        add('cache_observed','Review existing cache effectiveness',{'recorded_hits':s['cache_hits'],'recorded_requests':s['requests'],'cache_enabled_now':cache_enabled},
            'Review historical cache hits and only evaluate reuse of explicitly public, non-sensitive content under the existing policy.',
            'Historical hits may predate current policy; avoided tokens and monetary savings are unknown. Never enable caching for private content.')
    if s['multi_attempt_requests']:
        add('retry_review','Inspect repeated provider attempts',{'multi_attempt_requests':s['multi_attempt_requests'],'cross_model_attempt_requests':s['cross_model_attempt_requests']},
            'Review attempt failures and compare eligible fallback policies on matched tasks; retain reliability safeguards.',
            'Multiple attempts do not prove waste or imply that retries should be disabled.')
    a=s['accounting']; released=a['released_tokens']; unknown=a['reserved_tokens']['unknown']
    if released['total'] is not None and released['total']>0:
        add('released_reservations','Track released quota reservations',{'released_tokens_known_subtotal':released['total'],'known_attempts':released['known'],'unknown_attempts':released['unknown']},
            'Monitor reservation headroom and evaluate output caps on matched tasks.',
            'Released quota is not reduced inference computation or monetary savings.', 'observed')
    if unknown or a['unsettled_attempts']:
        add('accounting_coverage','Improve accounting evidence',{'missing_reservation_attempts':unknown,'unsettled_attempts':a['unsettled_attempts']},
            'Review newly recorded attempts and unresolved reservations; retain conservative accounting.',
            'Do not backfill unknown historical usage or refund uncertain attempts.')
    if s['tokens']['estimated']['attempts']:
        add('estimated_usage','Check provider usage reporting',{'estimated_attempts':s['tokens']['estimated']['attempts']},
            'Verify usage metadata on supported provider responses and completed streams.',
            'Estimated tokens are not validated provider usage.')
    lat=s['successful_latency']; al=s['successful_attempt_latency']
    if lat['samples']>=MIN_LATENCY_SAMPLES and lat['p95_ms']>=2000:
        add('latency_review','Investigate request latency',{'successful_samples':lat['samples'],'request_p95_ms':lat['p95_ms'],'attempt_samples':al['samples'],'attempt_p95_ms':al['p95_ms']},
            'Measure database, rate limiter, routing and provider stages separately before changing infrastructure.',
            'Mixed workloads, caching and retries affect these aggregates; subtracting percentiles does not isolate overhead.')
    real_models=[m for m in usage['models'] if m['provider']!='demo' and m['tokens']['reported']['attempts']>0]
    if len(real_models)>1:
        add('model_experiment','Compare models on matched tasks',{'models':[{'model':m['model'],'provider':m['provider'],'reported_attempts':m['tokens']['reported']['attempts']} for m in real_models]},
            'Use controlled evaluations with equivalent inputs, quality, capabilities and free-tier eligibility before changing routing.',
            'Historical workloads are not matched; no model ranking or automatic routing change.')
    price=s['configured_price_estimate_usd']
    if price['unknown']:
        add('cost_coverage','Treat cost estimates as incomplete',{'known_attempts':price['known'],'unknown_attempts':price['unknown']},
            'Keep verified free-tier limits and review provider billing separately; only use configured prices for labelled hypothetical comparisons.',
            'Unknown prices are not zero billed cost; no actual monetary savings can be calculated.')
    return {'schema_version':1,'rules_version':'1.0','app_id':usage['app_id'],'period':usage['period'],
            'generated_at_utc':datetime.now(timezone.utc).isoformat(),'mode':'advisory','llm_calls':0,
            'recommendations':items,'limitations':usage['limitations']+[
                'Rule thresholds are engineering heuristics, not statistical proof or alert settings.',
                'No automatic changes to models, prompts, caching, quotas or configuration.',
                'No actual billed cost or measured savings inferred.']}
