"""Optional offline Chromium DOM verification using an in-process test Gateway.

Requires already-installed Playwright and Chromium. Does not install/download
anything. Uses synthetic credentials, a temporary SQLite database and demo
models. Browser fetch is deliberately replaced by a controlled in-process
bridge: verifies actual DOM rendering and session logic, not HTTP/CSP transport.
"""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
MARKER = '<img data-gw-xss src=x onerror="window.__gw_xss=1">'
ATTRIBUTE = 'abc" data-gw-xss="yes" onmouseover="window.__gw_xss=1'

BOOT = r"""
({source}) => {
  const state=window.__fixture={calls:[],storageTouches:0,external:0,held:[],hold:'',changes:{}};
  const origin='https://fixture.invalid';
  const storage=new Proxy({}, {get(){state.storageTouches++;throw Error('Persistent storage accessed')},set(){state.storageTouches++;throw Error('Persistent storage modified')}});
  for(const name of ['localStorage','sessionStorage'])Object.defineProperty(window,name,{configurable:true,get(){state.storageTouches++;throw Error('Persistent storage accessed')}});
  Object.defineProperty(document,'cookie',{configurable:true,get(){state.storageTouches++;throw Error('Cookie accessed')},set(){state.storageTouches++;throw Error('Cookie modified')}});
  const mockFetch=async (path,opts={})=>{
    const u=new URL(path,origin);
    if(u.origin!==origin){state.external++;throw Error('External request blocked')}
    const route=u.pathname+u.search;
    state.calls.push({path:route,cache:opts.cache,credentials:opts.credentials,redirect:opts.redirect,auth:!!opts.headers?.Authorization});
    // Intentionally permit a held response to arrive after abort: epoch guards
    // must reject stale results independently of browser fetch cancellation.
    if(state.hold===route)return await new Promise(resolve=>state.held.push(data=>resolve(new Response(JSON.stringify(data),{status:200,headers:{'Content-Type':'application/json'}}))));
    if(opts.signal?.aborted)throw new DOMException('Aborted','AbortError');
    const result=await window.fixtureRequest({path:route,method:opts.method||'GET',headers:opts.headers||{},body:opts.body||null});
    if(opts.signal?.aborted)throw new DOMException('Aborted','AbortError');
    let data=result.text;
    const change=state.changes[route];
    if(change&&result.status===200){const d=JSON.parse(data);if(change.first)d[0][change.field]=change.value;else d[change.field]=change.value;data=JSON.stringify(d);}
    return new Response(data,{status:result.status,headers:{'Content-Type':'application/json'}});
  };
  new Function('location','fetch','localStorage','sessionStorage',source)({origin},mockFetch,storage,storage);
}
"""


def isolated_environment(tmp, admin):
    env = dict(os.environ)
    for name in ('REDIS_URL','CONCURRENCY_DATABASE_URL','CLOUD_PERFORMANCE_REDIS_URL',
                 'GROQ_API_KEY','GEMINI_API_KEY','OPENAI_API_KEY','OLLAMA_API_KEY',
                 'PGSERVICE','PGSERVICEFILE','PGHOSTADDR','GATEWAY_URL'):
        env.pop(name,None)
    env.update(APP_ENV='development',ADMIN_TOKEN=admin,MODELS_JSON='[]',
               DATABASE_URL='sqlite:///'+str(Path(tmp)/'browser.db'),DATA_DIR=str(Path(tmp)/'data'),
               AUTO_CREATE_SCHEMA='1',ABUSE_DISTRIBUTED='0',REPORT_SCHEDULER_ENABLED='0',
               SEMANTIC_CACHE='0',SEMANTIC_CACHE_REUSE='0',PGVECTOR_ENABLED='0',
               EMBEDDING_FREE_CONFIRMED='0',SIMULATE_GROQ_FAILURE='0',DATABASE_PREFER_IPV4='0')
    return env


def run(chromium=None):
    from playwright.sync_api import sync_playwright, expect
    from fastapi.testclient import TestClient
    checks=[]
    admin=secrets.token_urlsafe(40)
    with tempfile.TemporaryDirectory(prefix='gw_browser_verify_') as tmp, patch.dict(os.environ,isolated_environment(tmp,admin),clear=True):
        if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
        from gateway.main import create_app
        app_instance=create_app(os.environ['DATABASE_URL'])
        with TestClient(app_instance) as client:
            h={'Authorization':'Bearer '+admin}
            app=client.post('/admin/apps',headers=h,json={'name':MARKER}).raise_for_status().json()
            key=client.post('/admin/apps/'+app['id']+'/keys',headers=h).raise_for_status().json()
            client.post('/v1/chat/completions',headers={'Authorization':'Bearer '+key['key']},json={
                'model':'demo-primary','messages':[{'role':'user','content':'Public synthetic browser fixture'}]
            }).raise_for_status()
            client.post('/admin/prompts',headers=h,json={'app_id':app['id'],'name':'browser_fixture',
                'template':MARKER+' {{language}}'}).raise_for_status()
            def fixture_request(data):
                path=data['path']
                if not isinstance(path,str) or not path.startswith('/') or path.startswith('//'):
                    raise RuntimeError('Invalid fixture request')
                response=client.request(data['method'],path,headers=data['headers'],content=data['body'])
                return {'status':response.status_code,'text':response.text}
            with sync_playwright() as p:
                opts={'headless':True,'args':['--disable-background-networking','--disable-dev-shm-usage']}
                if chromium:opts['executable_path']=chromium
                browser=p.chromium.launch(**opts)
                try:
                    context=browser.new_context(service_workers='block',offline=True)
                    context.route('**/*',lambda route:route.abort())
                    def load(html_name,js_name,css_name):
                        page=context.new_page();page.set_default_timeout(8000)
                        page.expose_function('fixtureRequest',fixture_request)
                        html=(ROOT/'static'/html_name).read_text(encoding='utf-8')
                        html=re.sub(r'<script\b[^>]*\bsrc=[^>]*>\s*</script>','',html,flags=re.I)
                        html=re.sub(r'<link\b[^>]*\brel=["\']stylesheet["\'][^>]*>','',html,flags=re.I)
                        css=(ROOT/'static'/css_name).read_text(encoding='utf-8')
                        page.set_content(html.replace('</head>','<style>'+css+'</style></head>'))
                        page.evaluate(BOOT,{'source':(ROOT/'static'/js_name).read_text(encoding='utf-8')})
                        return page
                    page=load('index.html','app.js','style.css')
                    def record(name, condition=True):
                        if not condition:raise RuntimeError('Browser check failed: '+name)
                        checks.append(name)
                    def no_injection():
                        return page.locator('[data-gw-xss]').count()==0 and page.evaluate('window.__gw_xss !== 1')
                    def no_storage():return page.evaluate('__fixture.storageTouches===0')
                    def change_first(path,field,value):
                        page.evaluate('([p,f,v])=>__fixture.changes[p]={first:true,field:f,value:v}',[path,field,value])
                    def reset(path):page.evaluate('p=>delete __fixture.changes[p]',path)
                    def hold(path):page.evaluate('p=>{__fixture.held=[];__fixture.hold=p}',path)
                    def release(data):page.evaluate('d=>{__fixture.hold="";__fixture.held.shift()(d)}',data)
                    def pending():page.wait_for_function('__fixture.held.length===1')
                    def transport_flags():
                        return page.evaluate("__fixture.calls.length>0 && __fixture.calls.every(c=>c.cache==='no-store'&&c.credentials==='omit'&&c.redirect==='error') && __fixture.external===0")
                    page.locator('#token').fill(admin);page.locator('#login-form button').click()
                    expect(page.locator('#shell')).to_be_visible()
                    expect(page.locator('#content')).to_contain_text('Provider performance')
                    record('admin_login_and_cleared_password',page.locator('#token').input_value()=='' and page.locator('#api-docs').is_visible())
                    record('admin_no_persistent_storage_access',no_storage())
                    record('admin_fetch_security_options',transport_flags() and page.evaluate("__fixture.calls.filter(c=>c.path==='/health').every(c=>!c.auth)"))
                    change_first('/admin/keys','id',ATTRIBUTE)
                    page.locator('nav button[data-page=apps]').click()
                    expect(page.get_by_text(MARKER,exact=True).first).to_be_visible()
                    expect(page.locator('[data-rotate]')).to_have_count(1)
                    record('admin_app_name_rendered_as_text',no_injection())
                    record('admin_key_id_attribute_escaped',page.locator('[data-rotate]').get_attribute('data-rotate')==ATTRIBUTE and no_injection())
                    reset('/admin/keys');page.locator('#refresh').click()
                    expect(page.locator('[data-key]')).to_be_visible()
                    page.locator('[data-key]').click();expect(page.locator('#secret .secret')).to_be_visible()
                    record('generated_key_shown_only_in_current_view',no_storage())
                    change_first('/admin/requests','id',ATTRIBUTE)
                    page.locator('nav button[data-page=logs]').click();expect(page.locator('[data-log]')).to_have_count(1)
                    record('admin_request_id_attribute_escaped',page.locator('[data-log]').get_attribute('data-log')==ATTRIBUTE and no_injection())
                    reset('/admin/requests');change_first('/admin/prompts','id',ATTRIBUTE)
                    page.locator('nav button[data-page=prompts]').click();expect(page.locator('[data-prompt]')).to_have_count(1)
                    record('admin_prompt_id_attribute_escaped',page.locator('[data-prompt]').get_attribute('data-prompt')==ATTRIBUTE and no_injection())
                    page.locator('[data-prompt]').click();expect(page.locator('#prompt-detail')).to_contain_text(MARKER)
                    record('prompt_template_rendered_as_text',no_injection());reset('/admin/prompts')
                    page.locator('nav button[data-page=playground]').click();expect(page.locator('#play')).to_be_visible()
                    page.locator('#play [name=key]').fill('invalid-test-key');page.locator('#play button').click()
                    expect(page.locator('#reply')).to_contain_text('HTTP 401')
                    record('playground_key_cleared_without_admin_logout',page.locator('#play [name=key]').input_value()=='' and page.locator('#shell').is_visible())
                    hold('/admin/summary');page.locator('nav button[data-page=overview]').click();pending()
                    page.locator('#logout').click();expect(page.locator('#login')).to_be_visible();release({'requests':123})
                    page.wait_for_timeout(100)
                    record('admin_logout_blocks_late_response',page.locator('#content').inner_text()=='' and page.locator('#shell').is_hidden() and no_storage())
                    record('admin_all_requests_stayed_in_fixture',transport_flags())
                    page.close();page=load('client.html','client.js','client.css')
                    page.evaluate('(v)=>__fixture.changes["/v1/analytics/usage?days=7"]={field:"limitations",value:[v]}',MARKER)
                    page.locator('#key').fill(key['key']);page.locator('#login-form button').click()
                    expect(page.locator('#shell')).to_be_visible();expect(page.get_by_text(MARKER,exact=True)).to_be_visible()
                    record('client_untrusted_text_safe',no_injection())
                    record('client_no_persistent_storage_access',page.locator('#key').input_value()=='' and no_storage())
                    reset('/v1/analytics/usage?days=7');hold('/v1/analytics/usage?days=7')
                    page.locator('#refresh').click();pending();page.locator('#logout').click()
                    expect(page.locator('#login')).to_be_visible();release({'app_id':MARKER});page.wait_for_timeout(100)
                    record('client_logout_blocks_late_response',page.locator('#content').inner_text()=='' and page.locator('#identity').inner_text()=='' and no_storage())
                    page.locator('#key').fill(key['key']);page.locator('#login-form button').click();expect(page.locator('#shell')).to_be_visible()
                    client.post('/admin/keys/'+key['id']+'/revoke',headers=h).raise_for_status()
                    page.locator('#refresh').click();expect(page.locator('#login')).to_be_visible()
                    record('client_revoked_key_forces_signout',page.locator('#identity').inner_text()=='' and page.locator('#content').inner_text()=='' and no_storage())
                    record('client_fetch_security_options',transport_flags())
                    context.close()
                    return {'browser':browser.version,'mode':'offline DOM with in-process API bridge','checks':checks,'passed':len(checks),'external_llm_calls':0,'network_transport_tested':False}
                finally:browser.close()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--chromium',help='Path to an already installed Chromium/Chrome binary')
    args=p.parse_args()
    try:result=run(args.chromium)
    except ImportError:print('Optional browser probe requires existing Playwright; no installation performed.');return 2
    except Exception as exc:print('Browser verification failed ('+type(exc).__name__+'). Inspect locally; no exception text or credentials printed.');return 1
    print(json.dumps(result,indent=2));return 0


if __name__=='__main__':raise SystemExit(main())
