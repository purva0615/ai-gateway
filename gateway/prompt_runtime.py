"""Bounded literal template substitution. No expression evaluation or recursive rendering."""
import hashlib
import re
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr
from sqlalchemy import select
from .db import Prompt

TOKEN = re.compile(r'\{\{\s*([A-Za-z_][A-Za-z0-9_]{0,63})\s*\}\}')
MAX_TEMPLATE = 12000
MAX_RENDERED = 30000
MAX_VARIABLES = 32
MAX_VALUE = 2000

class PromptReference(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=100)
    version: StrictInt | Literal['latest'] = 'latest'
    variables: dict[str, StrictStr] = Field(default_factory=dict, max_length=MAX_VARIABLES)

class PromptError(ValueError):
    pass


def variables_required(template):
    if not isinstance(template, str) or not template.strip() or len(template) > MAX_TEMPLATE:
        raise PromptError('Invalid prompt template size')
    try:
        template.encode('utf-8')
    except UnicodeError:
        raise PromptError('Invalid prompt text encoding') from None
    if '{{{' in template or '}}}' in template:
        raise PromptError('Ambiguous template placeholder')
    remainder = TOKEN.sub('', template)
    if '{{' in remainder or '}}' in remainder:
        raise PromptError('Invalid template placeholder; use double braces with a simple variable name')
    names = set(TOKEN.findall(template))
    if len(names) > MAX_VARIABLES:
        raise PromptError('Too many template variables')
    return names


def render(template, variables):
    required = variables_required(template)
    if set(variables) != required:
        raise PromptError('Missing or unexpected prompt variables')
    if any(not isinstance(v, str) or len(v) > MAX_VALUE for v in variables.values()):
        raise PromptError('Invalid prompt variable size or type')
    result = TOKEN.sub(lambda m: variables[m.group(1)], template)
    if not result.strip() or len(result) > MAX_RENDERED:
        raise PromptError('Rendered prompt is empty or too large')
    try:
        result.encode('utf-8')
    except UnicodeError:
        raise PromptError('Invalid prompt text encoding') from None
    return result


def find_prompt(session, app_id, name, version):
    q = select(Prompt).where(Prompt.app_id == app_id, Prompt.name == name)
    if version == 'latest':
        q = q.order_by(Prompt.version.desc()).limit(1)
    elif type(version) is int and 1 <= version <= 2147483647:
        q = q.where(Prompt.version == version)
    else:
        raise PromptError('Invalid prompt version')
    return session.scalar(q)


def resolve(session, app_id, reference):
    entry = find_prompt(session, app_id, reference.name, reference.version)
    if entry is None:
        return None
    rendered = render(entry.template, reference.variables)
    # Record only the stored template fingerprint, never rendered variable values.
    identity = {'name': entry.name, 'version': entry.version,
                'template_sha256': hashlib.sha256(entry.template.encode('utf-8')).hexdigest()}
    return rendered, identity
