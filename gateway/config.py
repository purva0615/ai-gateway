import os, json, secrets
from pathlib import Path
from dataclasses import dataclass
from .production_security import environment, production_catalog, credential

@dataclass(frozen=True)
class Model:
    alias: str
    provider: str
    model: str
    context: int = 8192
    tier: str = 'balanced'
    tools: bool = False
    json_output: bool = False
    free_confirmed: bool = False
    input_price: float | None = None
    output_price: float | None = None

BASES = {'groq':'https://api.groq.com/openai/v1','gemini':'https://generativelanguage.googleapis.com/v1beta/openai','openai':'https://api.openai.com/v1','ollama':'http://localhost:11434/v1'}

def admin_secret():
    if environment() == 'production':
        return credential('ADMIN_TOKEN', minimum=32)
    value = os.getenv('ADMIN_TOKEN')
    if value:
        if len(value)<32: raise RuntimeError('ADMIN_TOKEN must be at least 32 characters')
        return value
    p=Path(os.getenv('DATA_DIR','data')); p.mkdir(exist_ok=True,parents=True)
    f=p/'admin-token'
    if not f.exists():
        try:
            fd=os.open(f,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            with os.fdopen(fd,'w') as s: s.write(secrets.token_urlsafe(40))
        except FileExistsError: pass
    return f.read_text().strip()

def models():
    if environment() == 'production':
        return production_catalog(Model)
    result=[Model('demo-primary','demo','demo-primary',tools=True,json_output=True,free_confirmed=True),Model('demo-backup','demo','demo-backup',tools=True,json_output=True,free_confirmed=True)]
    for item in json.loads(os.getenv('MODELS_JSON','[]')):
        m=Model(**item)
        if m.provider not in BASES or m.alias=='auto' or m.alias.startswith('demo-') or any(x.alias==m.alias for x in result): raise RuntimeError('Invalid model configuration')
        if m.context<256 or not m.free_confirmed or m.provider=='openai': continue # strict zero-cost mode, OpenAI paid API not enabled
        if m.provider=='ollama' or os.getenv(m.provider.upper()+'_API_KEY'): result.append(m)
    return {m.alias:m for m in result}
