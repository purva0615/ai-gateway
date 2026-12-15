"""Conservative public text cache policy. No network or database access."""
import hashlib
import json
import math
import re
import os

CACHE_SCHEMA = 'public-text-v2'


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def eligible(app, payload, headers):
    if not app.cache or headers.get('x-cache-public') != 'true':
        return False
    if any(payload.get(k) is not None for k in ('tools', 'tool_choice', 'response_format')) or payload.get('stream'):
        return False
    messages = payload.get('messages', [])
    if len(messages) != 1 or set(messages[0]) != {'role', 'content'}:
        return False
    content = messages[0]['content']
    return messages[0]['role'] == 'user' and isinstance(content, str) and bool(content.strip())


def identity(app_id, payload, candidates, headers):
    # Include full configured model identity, ordered policy candidates and client
    # prompt label. Operators bump CACHE_EPOCH if upstream aliases change in place.
    scope = digest([CACHE_SCHEMA, os.getenv('CACHE_EPOCH', '1'), app_id,
                    payload['model'], [vars(m) for m in candidates],
                    {k: v for k, v in payload.items() if k != 'messages'},
                    headers.get('x-prompt-version', ''),
                    os.getenv('EMBEDDING_MODEL', '')])
    return scope, digest([scope, payload])


def semantic_guard(content):
    # Only simple ASCII word sequences differing in outer spaces. No paraphrases,
    # punctuation, numbers, code, Unicode normalization, or case folding.
    if not isinstance(content, str) or len(content) > 4000:
        return None
    normalized = content.strip(' ')
    if not re.fullmatch(r'[A-Za-z]+(?: [A-Za-z]+)*', normalized):
        return None
    return digest([CACHE_SCHEMA, normalized])


def semantic_allowed(payload, headers):
    return (os.getenv('SEMANTIC_CACHE') == '1' and
            os.getenv('SEMANTIC_CACHE_REUSE') == '1' and
            headers.get('x-cache-semantic') == 'true' and
            semantic_guard(payload['messages'][0]['content']) is not None)


def safe_response(response, model):
    """Accept only complete plain-text answers; omit provider-private metadata."""
    if not isinstance(response, dict) or response.get('model') != model:
        return None
    choices = response.get('choices')
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        return None
    choice = choices[0]
    message = choice.get('message')
    if choice.get('finish_reason') != 'stop' or not isinstance(message, dict):
        return None
    if message.get('role') != 'assistant' or not isinstance(message.get('content'), str) or not message['content'].strip():
        return None
    if any(message.get(k) for k in ('tool_calls', 'function_call', 'refusal', 'audio', 'extra_content')):
        return None
    result = {k: response[k] for k in ('id', 'object', 'created', 'model', 'demo') if k in response and type(response[k]) in (str, int, bool)}
    result['choices'] = [{'index': 0, 'finish_reason': 'stop', 'message': {'role':'assistant', 'content':message['content']}}]
    usage = response.get('usage')
    if isinstance(usage, dict):
        result['usage'] = {k: usage[k] for k in ('prompt_tokens','completion_tokens','total_tokens') if type(usage.get(k)) is int and usage[k] >= 0}
    return result


def pack(response, model, guard):
    clean = safe_response(response, model)
    return canonical({'schema': CACHE_SCHEMA, 'guard': guard, 'response': clean}) if clean is not None else None


def unpack(entry, app_id, scope, model, now, guard=None, exact_id=None):
    if entry is None or entry.app_id != app_id or entry.scope != scope or not entry.expires > now:
        return None
    if exact_id is not None and entry.id != exact_id:
        return None
    try:
        data = json.loads(entry.response)
        if not isinstance(data, dict) or data.get('schema') != CACHE_SCHEMA:
            return None
        if guard is not None and data.get('guard') != guard:
            return None
        return safe_response(data.get('response'), model)
    except (ValueError, TypeError, OverflowError):
        return None


def valid_vector(v):
    return (isinstance(v, list) and len(v) == 768 and
            all(type(x) in (int, float) and math.isfinite(x) and abs(x) <= 1e6 for x in v) and any(v))


def similarity(a, stored):
    try:
        b = json.loads(stored)
        if not valid_vector(a) or not valid_vector(b):
            return 0.0
        denom = math.hypot(*a) * math.hypot(*b)
        return min(1.0, max(-1.0, math.fsum(x*y for x,y in zip(a,b))/denom)) if denom else 0.0
    except (ValueError, TypeError, OverflowError):
        return 0.0
