"""Independent, conservative embedding admission; no network operations."""
import os
from datetime import datetime, timezone


class EmbeddingBypass(Exception):
    """Semantic caching is optional; generation keeps its own limits."""


def reservation_plan(content, now=None):
    if os.getenv('EMBEDDING_FREE_CONFIRMED') != '1':
        raise EmbeddingBypass('free_tier_not_confirmed')
    if os.getenv('EMBEDDING_MODEL') != 'gemini-embedding-001' or not os.getenv('GEMINI_API_KEY'):
        raise EmbeddingBypass('embedding_not_configured')
    try:
        rpm = int(os.getenv('EMBEDDING_RPM', '2'))
        requests = int(os.getenv('EMBEDDING_DAILY_REQUEST_LIMIT', '20'))
        tokens = int(os.getenv('EMBEDDING_DAILY_TOKEN_LIMIT', '5000'))
        chars = int(os.getenv('EMBEDDING_MAX_INPUT_CHARS', '4000'))
        if not all(0 < n <= 2_000_000_000 for n in (rpm, requests, tokens, chars)):
            raise ValueError
    except ValueError:
        raise EmbeddingBypass('invalid_embedding_limits') from None
    if not isinstance(content, str) or not content.strip() or len(content) > chars:
        raise EmbeddingBypass('embedding_input_size')
    # UTF-8 byte count is a conservative local proxy, not provider token usage.
    amount = len(content.encode('utf-8'))
    if amount > tokens:
        raise EmbeddingBypass('embedding_input_budget')
    dt = now or datetime.now(timezone.utc)
    dt = dt.astimezone(timezone.utc)
    day, minute = dt.strftime('%Y%m%d'), dt.strftime('%Y%m%d%H%M')
    return (
        ('embedding:gemini:day:' + day, amount, tokens, 'embedding_daily_tokens'),
        ('embedding:gemini:req:' + day, 1, requests, 'embedding_daily_requests'),
        ('embedding:gemini:rpm:' + minute, 1, rpm, 'embedding_rpm'),
    )
