import os,json,time,uuid,math
import httpx
from .config import BASES,Model
class ProviderError(Exception):
    def __init__(self,status,code,retryable=False): self.status,self.code,self.retryable=status,code,retryable

def estimate(messages): return max(1, len(json.dumps(messages,ensure_ascii=False).encode())//3+8)
def estimate_payload(payload):
    # Include schema/tool context as well as messages. Still an estimate,
    # not a provider tokenizer or a guaranteed upper bound.
    parts = list(payload['messages'])
    for key in ('tools', 'tool_choice', 'response_format'):
        if payload.get(key) is not None:
            parts.append({key: payload[key]})
    return estimate(parts)


def reported_counts(report):
    if not isinstance(report, dict):
        return None
    inp = report.get('prompt_tokens')
    out = report.get('completion_tokens')
    if any(type(v) is not int or not 0 <= v <= 2147483647 for v in (inp, out)):
        return None
    if inp + out > 2147483647:
        return None
    return inp, out


def trusted_total(report):
    counts = reported_counts(report)
    if counts is None or counts[0] <= 0:
        return None
    total = report.get('total_tokens')
    if type(total) is not int or not sum(counts) <= total <= 2147483647:
        return None
    return total


def generated_bytes(message):
    # Count generated text and function arguments, not response metadata.
    if not isinstance(message, dict):
        return 0
    n = 0
    for key in ('content', 'reasoning', 'reasoning_content', 'refusal'):
        value = message.get(key)
        if isinstance(value, str):
            n += len(value.encode('utf-8'))
    calls = message.get('tool_calls')
    if isinstance(calls, list):
        for call in calls:
            function = call.get('function') if isinstance(call, dict) else None
            if isinstance(function, dict):
                for key in ('name', 'arguments'):
                    value = function.get(key)
                    if isinstance(value, str):
                        n += len(value.encode('utf-8'))
    return n


def usage(data,payload,stream_bytes=None):
    counts = reported_counts(data.get('usage'))
    if counts is not None:
        return (*counts, False)
    if stream_bytes is None:
        stream_bytes = sum(generated_bytes(c.get('message'))
                           for c in (data.get('choices') or [])
                           if isinstance(c, dict))
    return estimate_payload(payload), (stream_bytes + 2)//3, True
class Provider:
    async def generate(self,model,payload): raise NotImplementedError
    async def stream(self,model,payload): raise NotImplementedError
class Demo(Provider):
    async def generate(self,model,payload):
        if model.model=='demo-primary' and any('[simulate-503]' in str(x.get('content')) for x in payload['messages']): raise ProviderError(503,'demo_simulated_failure',True)
        text=next((m.get('content','') for m in reversed(payload['messages']) if m['role']=='user'),'')
        msg={'role':'assistant','content':json.dumps({'answer':'Demo response','source':'deterministic fixture'}) if payload.get('response_format') else 'DEMO (no model inference): '+str(text)[:500]}
        if payload.get('tools'):
            msg={'role':'assistant','content':None,'tool_calls':[{'id':'demo_call','type':'function','function':{'name':payload['tools'][0]['function']['name'],'arguments':'{}'}}]}
        out=max(1,len(json.dumps(msg))//4); inp=estimate(payload['messages'])
        return {'id':'demo-'+uuid.uuid4().hex,'object':'chat.completion','created':int(time.time()),'model':model.model,'choices':[{'index':0,'message':msg,'finish_reason':'tool_calls' if payload.get('tools') else 'stop'}],'usage':{'prompt_tokens':inp,'completion_tokens':out,'total_tokens':inp+out},'demo':True}
    async def stream(self,model,payload):
        d=await self.generate(model,payload)
        for part in (d['choices'][0]['message'].get('content') or '').split(' '):
            yield {'id':d['id'],'object':'chat.completion.chunk','created':d['created'],'model':model.model,'choices':[{'index':0,'delta':{'content':part+' '},'finish_reason':None}]}
        yield {'id':d['id'],'object':'chat.completion.chunk','model':model.model,'choices':[{'index':0,'delta':{},'finish_reason':'stop'}],'usage':d['usage']}
class Compatible(Provider):
    def __init__(self,client): self.client=client
    def settings(self,m,p):
        base=BASES[m.provider]
        if m.provider=='ollama': base=os.getenv('OLLAMA_BASE_URL',base)
        key=os.getenv(m.provider.upper()+'_API_KEY','')
        body={**p,'model':m.model}; body.pop('stream_options',None)
        return base.rstrip('/')+'/chat/completions',{'Authorization':'Bearer '+key} if key else {},body
    def check(self,r):
        if r.status_code>=400: raise ProviderError(r.status_code,'upstream_'+str(r.status_code),r.status_code in {408,429,500,502,503,504})
    async def generate(self,m,p):
        # Development-only fault injection
        if (
            os.getenv("APP_ENV") == "development"
            and os.getenv("SIMULATE_GROQ_FAILURE") == "1"
            and m.provider == "groq"
        ):
            raise ProviderError(
                503,
                "simulated_groq_failure",
                True
            )

        url,h,b=self.settings(m,p)
        try:
            r=await self.client.post(url,headers=h,json=b); self.check(r); d=r.json()
            if (not isinstance(d,dict) or not isinstance(d.get('choices'),list) or not d['choices']
                or any(not isinstance(c,dict) or not isinstance(c.get('message'),dict) for c in d['choices'])):
                raise ProviderError(502,'malformed_upstream',True)
            return d
        except httpx.TimeoutException: raise ProviderError(504,'upstream_timeout',True)
        except httpx.HTTPError: raise ProviderError(502,'upstream_network',True)
        except (ValueError,AttributeError): raise ProviderError(502,'malformed_upstream',True)
    async def stream(self,m,p):
        url,h,b=self.settings(m,p)
        try:
            async with self.client.stream('POST',url,headers=h,json=b) as r:
                self.check(r)
                done=False
                async for line in r.aiter_lines():
                    if not line.startswith('data:'): continue
                    val=line[5:].strip()
                    if val=='[DONE]': done=True; break
                    d=json.loads(val)
                    if (not isinstance(d,dict) or 'error' in d or not isinstance(d.get('choices'),list)
                        or any(not isinstance(c,dict) or not isinstance(c.get('delta'),dict) for c in d['choices'])):
                        raise ProviderError(502,'malformed_stream',True)
                    yield d
                if not done: raise ProviderError(502,'incomplete_stream',True)
        except httpx.TimeoutException: raise ProviderError(504,'upstream_timeout',True)
        except httpx.HTTPError: raise ProviderError(502,'upstream_network',True)
        except (ValueError,AttributeError): raise ProviderError(502,'malformed_stream',True)
