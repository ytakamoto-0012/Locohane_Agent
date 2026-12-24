"""UI の実装を入れ替えたとき、画面へ届くものが変わっていないかを確かめる（src/ui/DESIGN.md「確認の方法」）。

旧版と新版のアプリを別々のデータフォルダで同時に起動し、模擬の LLM サーバーと Socket.IO クライアントで同じ操作をして、
届いたイベントの種類・形・順序と HTTP の応答を比べる。本物の LLM・データ・設定は使わない。ポート 18790〜18794 を使う。

    python tools/ui_wire_compare.py <旧版のフォルダ>[@実装] <新版のフォルダ>[@実装] <作業フォルダ>

src/ui/__main__.py が無い版（v0.16.3 以前）は `chainlit run` で起動する。その版と段階 4 より前の版を動かすには、
その版の依存を入れた Python を OLD_PYTHON・NEW_PYTHON で指定する。@実装 は、[ui].backend があった版で native か chainlit を選ぶ。
わざと変えた応答（EXPECTED）は、違っていても DIFF に数えない。

旧版・新版のフォルダには .env を置かない（git archive で取り出したものなど）。作業フォルダに両版の記録
（old.json・new.json）・ログ・データができる。終わったら手で消してよい。違いがあれば終了コード 1。
"""

import asyncio,json,os,re,subprocess,sys,time,uuid
from pathlib import Path
import aiohttp, socketio
from aiohttp import web
OLD,NEW=((Path(a.partition('@')[0]).resolve(),a.partition('@')[2] or 'native') for a in sys.argv[1:3]); ROOT=Path(sys.argv[3]).resolve(); ROOT.mkdir(parents=True,exist_ok=True); LLM=18790
UID=re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')

# 画面が使わないため、自前の実装で無くした・減らしたもの（src/ui/DESIGN.md）
EXPECTED={'http /project/settings?language=ja','http /auth/config','http /project/translations?language=ja',
  'login http /auth/config','login foreign file','login missing session','login logout'}

async def llm(req):
    b=await req.json(); ms=b['messages']
    def txt(m):
        c=m.get('content') or ''
        return c if isinstance(c,str) else ' '.join(p.get('text','') for p in c if isinstance(p,dict))
    users=[txt(m) for m in ms if m['role']=='user']; last=ms[-1]; tools=b.get('tools') or []
    call=None; text='こんにちは。模擬の返答です。'; delay=0.02
    if tools and last['role']!='tool' and users and 'CHOICE' in users[-1]:
        call={'index':0,'id':'call_1','type':'function','function':{'name':'ask_user_choice','arguments':json.dumps({'question':'どちら?','choices':['A','B']})}}
    elif tools and last['role']!='tool' and users and 'FORM' in users[-1]:
        call={'index':0,'id':'call_2','type':'function','function':{'name':'AskUserQuestion','arguments':json.dumps({'question':'何を?','labels':['名前','数量']})}}
    elif tools and last['role']!='tool' and users and 'CAD' in users[-1]:
        call={'index':0,'id':'call_3','type':'function','function':{'name':'show_cad_viewer','arguments':json.dumps({'question':'形を確認','code':'import cadquery as cq\nresult = cq.Workplane().box(10, 20, 30)'})}}
    elif 'LANG' in (users or [''])[-1]: text='言語指示: '+' '.join(sorted(set(re.findall(r'(?:Respond|Answer|Reply|respond|answer|reply)[^.\n]{0,40}(?:Japanese|English)',' '.join(txt(m) for m in ms if m['role']=='system')))))[:200]
    elif last['role']=='tool': text='結果: '+txt(last)[:200]
    elif users and 'SLOW' in users[-1]: text='ゆっくり'*40; delay=0.1
    def ch(d,f=None): return {'id':'x','object':'chat.completion.chunk','created':1,'model':'m','choices':[{'index':0,'delta':d,'finish_reason':f}]}
    u={'prompt_tokens':10,'completion_tokens':5,'total_tokens':15}
    if not b.get('stream'):
        m={'role':'assistant','content':None if call else text}
        if call: m['tool_calls']=[call]
        return web.json_response({'id':'x','object':'chat.completion','created':1,'model':'m','choices':[{'index':0,'message':m,'finish_reason':'tool_calls' if call else 'stop'}],'usage':u})
    r=web.StreamResponse(headers={'Content-Type':'text/event-stream'}); await r.prepare(req)
    async def w(o): await r.write(('data: '+(o if isinstance(o,str) else json.dumps(o))+'\n\n').encode())
    try:
        if call: await w(ch({'role':'assistant','tool_calls':[call]})); await w(ch({},'tool_calls'))
        else:
            for i in range(0,len(text),4): await w(ch({'role':'assistant','content':text[i:i+4]})); await asyncio.sleep(delay)
            await w(ch({},'stop'))
        await w({'id':'x','object':'chat.completion.chunk','created':1,'model':'m','choices':[],'usage':u}); await w('[DONE]')
    except (ConnectionError,asyncio.CancelledError): pass
    return r

def shape(d,k=''):
    """値ではなく形（キー・型・名前）を記録する"""
    if isinstance(d,dict): return {x:shape(d[x],x) for x in sorted(d)}
    if isinstance(d,list): return [shape(x) for x in d[:3]]
    if k in('type','name','interaction','status','isError') : return UID.sub('<id>',str(d))
    if k=='output' and isinstance(d,str): return re.sub(r'\d+','0',UID.sub('<id>',re.sub(r'data_(old|new)','data',d)))[:60]
    return type(d).__name__

class Client:
    def __init__(s,port,sid,thread=None,cookie=None,answer=True): s.port,s.sid,s.thread,s.ev=port,sid,thread,[]; s.cookie=cookie; s.answer=answer; s.new()
    def new(s):
        s.io=socketio.AsyncClient(reconnection=False)
        @s.io.on('*')
        async def any_(e,*a): s.ev.append((e,a[0] if a else None))
        @s.io.on('ask')
        async def ask(d):
            s.ev.append(('ask',d)); await asyncio.sleep(.3 if s.answer else 99)
            if d['spec']['type']=='element': return {'submitted':True,'values':['x','3']}
            return next((x for e,x in reversed(s.ev) if e=='action' and x['name']=='choice_0'),None)
    async def go(s):
        await s.io.connect(f'http://127.0.0.1:{s.port}',socketio_path='/ws/socket.io',transports=['websocket'],headers={'Cookie':s.cookie} if s.cookie else {},auth={'sessionId':s.sid,'clientType':'webapp','threadId':s.thread or '','userEnv':json.dumps({'LOCOHANE_LANG':'en' if s.cookie else 'ja'}),'chatProfile':''})
        await s.io.emit('connection_successful')
    async def say(s,t):
        await s.io.emit('client_message',{'message':{'id':str(uuid.uuid4()),'threadId':'','name':'user','type':'user_message','output':t,'createdAt':'2026-01-01T00:00:00Z'},'fileReferences':[]})
    async def saw(s,name,start,limit=15):
        t=time.time()
        while time.time()-t<limit:
            if any(e==name for e,_ in s.ev[start:]): return True
            await asyncio.sleep(.05)
        return False
    async def until(s,name,start,limit=25):
        t=time.time()
        while time.time()-t<limit:
            if any(e==name for e,_ in s.ev[start:]):
                k=len(s.ev); await asyncio.sleep(1.5)
                if len(s.ev)==k and s.ev[-1][0]!='ask': return True
            else: await asyncio.sleep(.05)
        return False

def summarize(ev):
    """同じイベントの連続（トークンのストリーミング・途中経過の更新）は回数が毎回変わるため 1 つにまとめる"""
    out=[]
    for e,d in ev:
        x=(e,json.dumps(shape(d),ensure_ascii=False,sort_keys=True))
        if not out or out[-1]!=x: out.append(x)
    return out

kinds=lambda ev:[('events',','.join(sorted({e for e,_ in ev})))]

async def anonymous(res,port,h,get):
    c=Client(port,str(uuid.uuid4())); await c.go(); await asyncio.sleep(1.5); res['01_connect']=summarize(c.ev)
    for key,msg in (('02_text','hello'),('03_choice','CHOICE'),('03_form','FORM')):
        n=len(c.ev); await c.say(msg); ok=await c.until('task_end',n); res[key]=[('finished',str(ok))]+summarize(c.ev[n:])
    tid=next(d['thread_id'] for e,d in c.ev if e=='first_interaction')
    n=len(c.ev); await c.say('SLOW'); await asyncio.sleep(1.2); await c.io.disconnect(); await asyncio.sleep(.5); c.new(); m=len(c.ev); await c.go()
    await asyncio.sleep(1.2)
    res['04_reconnect_midturn']=kinds(c.ev[m:]); n=len(c.ev); await c.io.emit('stop'); ok=await c.until('task_end',n,8); res['05_stop']=[('finished',str(ok))]+kinds(c.ev[n:])
    await c.io.disconnect()
    r=Client(port,str(uuid.uuid4()),tid); await r.go(); ok=await r.until('resume_thread',0,8); res['06_resume']=[('finished',str(ok))]+kinds(r.ev)
    th=next((d for e,d in r.ev if e=='resume_thread'),{}); res['07_resumed_steps']=[('step',f"{s['type']}|{s['name']}") for s in th.get('steps',[])]
    for path in ('/','/project/settings?language=ja','/user','/auth/config','/locohane/version','/locohane/ui-config','/locohane/threads',f'/locohane/threads/{tid}','/locohane/threads/generating','/project/translations?language=ja','/no/such/page','/public/custom.css'):
        res['http '+path.replace(tid,'<tid>')]=[await get(path)]
    f=aiohttp.FormData(); f.add_field('file',b'abc',filename='a.txt',content_type='text/plain'); res['http upload']=[await get(f'/project/file?session_id={r.sid}','POST',data=f)]
    await r.io.disconnect()
    # 選択肢を出している間に繋ぎ直しても、答えられる
    a=Client(port,str(uuid.uuid4()),answer=False); await a.go(); await asyncio.sleep(1); await a.say('CHOICE'); await a.saw('ask',0)
    await a.io.disconnect(); await asyncio.sleep(.5); a.new(); a.answer=True; m=len(a.ev); await a.go()
    ok=await a.saw('ask',m,8) and await a.until('task_end',m,15); res['08_ask_reconnect']=[('finished',str(ok)),('answered',str(any('A' in str(d.get('output')) for e,d in a.ev[m:] if isinstance(d,dict))))]+kinds(a.ev[m:])
    # 生成中の会話を別のタブで開き、そこから追加の指示を入れる
    tid=next(d['thread_id'] for e,d in a.ev if e=='first_interaction'); await a.say('SLOW'); await asyncio.sleep(1)
    t=Client(port,str(uuid.uuid4()),tid); await t.go(); await t.saw('resume_thread',0,8); n=len(a.ev); m=len(t.ev)
    res['09_inject']=[await get(f'/locohane/threads/{tid}/inject','POST',json={'text':'追加の指示','id':'inj-1','sessionId':t.sid})]
    ok=await a.until('task_end',n,8); res['10_inject_owner']=[('finished',str(ok))]+kinds(a.ev[n:]); res['11_inject_other_tab']=kinds(t.ev[m:])
    await a.io.disconnect(); await t.io.disconnect()

async def login(res,port,h,get):
    async def signin(user,pw):
        async with h.post(f'http://127.0.0.1:{port}/login',data={'username':user,'password':pw}) as r:
            cookie='; '.join(c.split(';')[0] for c in r.headers.getall('Set-Cookie',[]))
            attrs=[re.sub(r'=.*','',c.split(';')[0])+';'+';'.join(sorted(x.strip().lower() for x in c.split(';')[1:])) for c in r.headers.getall('Set-Cookie',[])]
            h.cookie_jar.clear(); return cookie,[(r.status,json.dumps(shape(await r.json()),sort_keys=True)),*[('cookie',x) for x in attrs]]
    async def refused(**k):
        c=Client(port,str(uuid.uuid4()),**k)
        try: await c.go()
        except socketio.exceptions.ConnectionError as e: return [('refused',str(e)[:80])]
        await c.io.disconnect(); return [('refused','no')]
    for path in ('/','/auth/config','/user','/project/settings?language=ja','/locohane/threads'): res['login http '+path]=[await get(path)]
    res['login wrong password']=(await signin('user_a','x'))[1]
    ca,res['login ok']=await signin('user_a','pw-a'); cb,_=await signin('user_b','pw-b'); A,B={'Cookie':ca},{'Cookie':cb}
    res['login no cookie']=await refused(); res['login bad cookie']=await refused(cookie='access_token=xxx')
    res['login user']=[await get('/user',headers=A)]
    c=Client(port,str(uuid.uuid4()),cookie=ca); await c.go(); await asyncio.sleep(1); await c.say('hello'); ok=await c.until('task_end',0); await c.say('LANG'); await c.until('task_end',len(c.ev))
    res['login chat']=[('finished',str(ok))]+summarize(c.ev); tid=next(d['thread_id'] for e,d in c.ev if e=='first_interaction')
    res['login own threads']=[await get('/locohane/threads',headers=A)]; res['login foreign threads']=[await get('/locohane/threads',headers=B)]
    res['login foreign thread']=[await get(f'/locohane/threads/{tid}',headers=B)]; res['login foreign resume']=await refused(cookie=cb,thread=tid)
    res['login foreign session']=[]
    x=Client(port,c.sid,cookie=cb)
    try: await x.go(); res['login foreign session']=[('refused','no')]
    except socketio.exceptions.ConnectionError as e: res['login foreign session']=[('refused',str(e)[:80])]
    async def up(sid,H):
        f=aiohttp.FormData(); f.add_field('file',b'abc',filename='a.txt',content_type='text/plain')
        async with h.post(f'http://127.0.0.1:{port}/project/file?session_id={sid}',data=f,headers=H) as r: return r.status,(await r.json()).get('id')
    st,fid=await up(c.sid,A); res['login own upload']=[('status',str(st))]; res['login own file']=[await get(f'/project/file/{fid}?session_id={c.sid}',headers=A)]
    res['login foreign file']=[await get(f'/project/file/{fid}?session_id={c.sid}',headers=B)]; res['login missing session']=[('status',str((await up('nope',A))[0]))]
    act={'name':'nope','payload':{},'label':'','tooltip':'','id':'x','forId':None}
    res['login unknown action']=[('status',str((await get('/project/action','POST',headers=A,json={'sessionId':c.sid,'action':act}))[0]))]
    await c.io.disconnect(); r=Client(port,str(uuid.uuid4()),tid,cookie=ca); await r.go(); ok=await r.until('resume_thread',0,8); res['login resume']=[('finished',str(ok))]+summarize(r.ev); await r.io.disconnect()
    async with h.post(f'http://127.0.0.1:{port}/logout',headers=A) as q: res['login logout']=[(q.status,'|'.join(re.sub(r'expires=[^;]*','expires',x) for x in q.headers.getall('Set-Cookie',[])))]

async def run(label,side,port,scenario,login=False):
    cwd,backend=side; name=label+('_login' if login else '')
    env={k:v for k,v in os.environ.items() if not k.startswith(('AUTH_','CHAINLIT_','LOCOHANE_'))}
    data=ROOT/f'data_{name}_{int(time.time())}'
    env.update(COMMON_DATA_DIR=str(data),INSTANCES_DIR=str(ROOT/f'inst_{name}'),AUTH_ENABLED=str(login).lower(),UI_BACKEND=backend,MCP_ENABLED='false',PYTHONUTF8='1',NO_PROXY='*',
      LLM_MAIN_URL=json.dumps([{'base_url':f'http://127.0.0.1:{LLM}/v1','api_key':'x','model':'m'}]),LLM_SUB_URL='')
    if login: env.update(AUTH_REQUIRE_PASSWORD='true',AUTH_USERS='[["user_a","pw-a"],["user_b","pw-b"]]',CHAINLIT_AUTH_SECRET='k'*48,LOCOHANE_AUTH_SECRET='k'*48)
    entry=['src.ui'] if (cwd/'src/ui/__main__.py').exists() else ['chainlit','run']
    log=open(ROOT/f'{name}.log','wb')
    p=subprocess.Popen([os.getenv(label.upper()+'_PYTHON') or sys.executable,'-m',*entry,'app.py','--host','127.0.0.1','--port',str(port),'--headless'],cwd=cwd,env=env,stdout=log,stderr=log)
    res={}
    try:
        async with aiohttp.ClientSession() as h:
            async def get(path,method='GET',**k):
                async with h.request(method,f'http://127.0.0.1:{port}{path}',**k) as r:
                    b=await r.read()
                    try: body=shape(json.loads(b))
                    except Exception: body=f'{r.content_type}'
                    return r.status,json.dumps(body,ensure_ascii=False,sort_keys=True)
            for _ in range(240):
                try:
                    if (await get('/health'))[0]==200: break
                except aiohttp.ClientError: pass
                if p.poll() is not None: raise RuntimeError(name+' exited')
                await asyncio.sleep(.25)
            await scenario(res,port,h,get)
    finally:
        p.terminate(); p.wait(20); log.close()
    return res

async def main():
    a=web.Application(client_max_size=2**26); a.router.add_post('/v1/chat/completions',llm); a.router.add_get('/{x:.*}',lambda r:web.json_response({'data':[{'id':'m'}]}))
    rn=web.AppRunner(a); await rn.setup(); await web.TCPSite(rn,'127.0.0.1',LLM).start()
    t=time.time(); r=await asyncio.gather(run('old',OLD,18791,anonymous),run('new',NEW,18792,anonymous),run('old',OLD,18793,login,True),run('new',NEW,18794,login,True)); old,new=r[0]|r[2],r[1]|r[3]
    (ROOT/'old.json').write_text(json.dumps(old,ensure_ascii=False,indent=1),encoding='utf-8'); (ROOT/'new.json').write_text(json.dumps(new,ensure_ascii=False,indent=1),encoding='utf-8')
    diff=0
    for k in old:
        o,n=[[tuple(x) for x in v[k]] for v in (old,new)]; same=(sorted(o)==sorted(n)) if k[:2]=='03' else o==n
        print('SAME' if same else 'EXPECTED' if k in EXPECTED else 'DIFF',k,len(old[k]),'|',' '.join(str(x[0]) if k[0]=='0' and k[1] in '123' else '='.join(map(str,x))[:110] for x in old[k][:14])[:330])
        diff+=not same and k not in EXPECTED
        if not same: print('   new:',' '.join('='.join(map(str,x))[:110] for x in new[k][:14])[:400])
    print('sec',round(time.time()-t)); return 1 if diff else 0
if __name__=='__main__': sys.exit(asyncio.run(main()))
