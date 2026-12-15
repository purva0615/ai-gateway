"""Explicit, quota-limited live benchmark; no secrets in output. Run only on free plans."""
import argparse, os, time, json, httpx
p=argparse.ArgumentParser();p.add_argument('--url',default='http://127.0.0.1:8000');p.add_argument('--models',nargs='+',required=True);p.add_argument('--confirm-free',action='store_true');a=p.parse_args()
if not a.confirm_free: p.error('Confirm your provider accounts have billing disabled with --confirm-free')
key=os.environ['GATEWAY_KEY']; results=[]
for model in a.models:
    for prompt,expected in [('Reply with exactly the word BLUE.','BLUE'),('What is 2 + 2? Reply with only the number.','4')]:
        t=time.perf_counter()
        try:
            r=httpx.post(a.url.rstrip('/')+'/v1/chat/completions',headers={'Authorization':'Bearer '+key},json={'model':model,'messages':[{'role':'user','content':prompt}],'max_tokens':256,'temperature':0},timeout=60);d=r.json();content=d.get('choices',[{}])[0].get('message',{}).get('content','') or ''
            results.append({'model':model,'status':r.status_code,'pass':r.status_code==200 and not d.get('demo') and content.strip()==expected,'latency_ms':round((time.perf_counter()-t)*1000),'usage':d.get('usage'),
'expected':expected,
'actual':content,
'finish_reason':d.get('choices',[{}])[0].get('finish_reason')})
        except httpx.HTTPError as e: results.append({'model':model,'error':type(e).__name__})
print(json.dumps(results,indent=2))
