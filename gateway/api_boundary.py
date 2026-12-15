"""Bounded HTTP body intake and privacy-preserving request validation."""
import asyncio
import json
import math
import re

from starlette.responses import JSONResponse

MAX_BODY_BYTES = 128 * 1024
BODY_TIMEOUT_SECONDS = 15
MAX_JSON_DEPTH = 40
_FUNCTION_NAME = re.compile(r'[A-Za-z0-9_-]{1,64}\Z')


def bearer_token(headers):
    values = headers.getlist('authorization')
    if len(values) != 1:
        return ''
    scheme, sep, token = values[0].partition(' ')
    if (not sep or scheme.lower() != 'bearer' or not 1 <= len(token) <= 512
            or any(not 33 <= ord(c) <= 126 for c in token)):
        return ''
    return token


def _valid_json(body):
    # Bound nesting and reject values which cannot safely be serialized to UTF-8.
    value = json.loads(body.decode('utf-8'))
    stack = [(value, 0)]
    while stack:
        node, depth = stack.pop()
        if depth > MAX_JSON_DEPTH:
            raise ValueError('JSON nesting limit')
        if isinstance(node, dict):
            for key, child in node.items():
                key.encode('utf-8')
                stack.append((child, depth + 1))
        elif isinstance(node, list):
            stack.extend((child, depth + 1) for child in node)
        elif isinstance(node, str):
            node.encode('utf-8')
        elif isinstance(node, float) and not math.isfinite(node):
            raise ValueError('Non-finite JSON number')


class APIBoundary:
    """Read at most the configured limit before routing; replay accepted bodies.

    The timeout covers body intake, not provider execution or SSE output.
    Telemetry remains outside this middleware and observes early responses.
    """
    def __init__(self, app, max_bytes=MAX_BODY_BYTES, timeout=BODY_TIMEOUT_SECONDS):
        self.app, self.max_bytes, self.timeout = app, max_bytes, timeout

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        path = scope.get('path', '')
        async def secured_send(message):
            if message['type'] == 'http.response.start':
                security = {b'x-content-type-options': b'nosniff',
                            b'referrer-policy': b'no-referrer', b'x-frame-options': b'DENY'}
                if path not in {'/docs', '/redoc', '/docs/oauth2-redirect'}:
                    security[b'content-security-policy'] = b"default-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"
                if path.startswith(('/admin', '/v1')) or message['status'] >= 400:
                    security[b'cache-control'] = b'no-store'
                message = {**message, 'headers': [(k,v) for k,v in message.get('headers', [])
                           if k.lower() not in security] + list(security.items())}
            await send(message)
        async def reject(status, detail):
            await JSONResponse({'error': {'message': detail, 'type': 'gateway_error', 'code': status}},
                               status_code=status)(scope, receive, secured_send)
        headers = scope.get('headers', [])
        lengths = [v for k,v in headers if k.lower() == b'content-length']
        declared = None
        if lengths:
            if len(lengths) != 1 or not lengths[0].isdigit() or len(lengths[0]) > 20:
                return await reject(400, 'Invalid length')
            declared = int(lengths[0])
            if declared > self.max_bytes:
                return await reject(413, 'Request too large')
        body = bytearray()
        oversize = False
        try:
            async with asyncio.timeout(self.timeout):
                while True:
                    message = await receive()
                    if message['type'] == 'http.disconnect':
                        return
                    chunk = message.get('body', b'')
                    if len(chunk) > self.max_bytes - len(body):
                        oversize = True
                        break
                    body.extend(chunk)
                    if not message.get('more_body', False):
                        break
        except TimeoutError:
            return await reject(408, 'Request body timeout')
        if oversize:
            return await reject(413, 'Request too large')
        if declared is not None and declared != len(body):
            return await reject(400, 'Invalid length')
        content_type = next((v for k,v in headers if k.lower() == b'content-type'), b'').split(b';',1)[0].strip().lower()
        if body and (not content_type or content_type == b'application/json' or content_type.endswith(b'+json')):
            try:
                _valid_json(body)
            except (ValueError, UnicodeError, RecursionError, OverflowError):
                return await reject(422, 'Invalid request body')
        accepted = bytes(body)
        del body
        replayed = False
        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {'type': 'http.request', 'body': accepted, 'more_body': False}
            return await receive()
        await self.app(scope, replay, secured_send)


def _name(value):
    return isinstance(value, str) and _FUNCTION_NAME.fullmatch(value) is not None


def validate_tools(tools):
    if tools is None:
        return tools
    if len(tools) > 32:
        raise ValueError('Too many tools')
    names = set()
    for tool in tools:
        fn = tool.get('function')
        if tool.get('type') != 'function' or not isinstance(fn, dict) or not _name(fn.get('name')):
            raise ValueError('Invalid function tool')
        name = fn['name']
        if name in names:
            raise ValueError('Duplicate function name')
        names.add(name)
        if 'description' in fn and not isinstance(fn['description'], str):
            raise ValueError('Invalid function description')
        if 'parameters' in fn and not isinstance(fn['parameters'], dict):
            raise ValueError('Invalid function parameters')
        if 'strict' in fn and type(fn['strict']) is not bool:
            raise ValueError('Invalid function strict flag')
    return tools


def validate_calls(calls):
    if calls is None:
        return calls
    if len(calls) > 32:
        raise ValueError('Too many tool calls')
    ids = set()
    for call in calls:
        fn = call.get('function')
        cid = call.get('id')
        if (call.get('type') != 'function' or not isinstance(cid, str) or not 1 <= len(cid) <= 256
                or cid in ids or not isinstance(fn, dict) or not _name(fn.get('name'))
                or not isinstance(fn.get('arguments'), str)):
            raise ValueError('Invalid tool call')
        ids.add(cid)
    return calls


def validate_choice(choice, tools):
    if choice is None:
        return
    if isinstance(choice, str):
        if choice not in {'none', 'auto', 'required'} or (choice == 'required' and not tools):
            raise ValueError('Invalid tool choice')
        return
    fn = choice.get('function')
    if (choice.get('type') != 'function' or not isinstance(fn, dict) or not _name(fn.get('name'))
            or fn['name'] not in {t['function']['name'] for t in tools or []}):
        raise ValueError('Invalid tool choice')


def validate_format(fmt):
    if fmt is None:
        return fmt
    kind = fmt.get('type')
    if kind not in ('text', 'json_object', 'json_schema'):
        raise ValueError('Invalid response format')
    if kind == 'json_schema':
        schema = fmt.get('json_schema')
        if not isinstance(schema, dict) or not _name(schema.get('name')) or not isinstance(schema.get('schema'), dict):
            raise ValueError('Invalid response schema')
        if 'strict' in schema and type(schema['strict']) is not bool:
            raise ValueError('Invalid schema strict flag')
    return fmt
