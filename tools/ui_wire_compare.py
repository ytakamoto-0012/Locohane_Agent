"""UI の実装を入れ替えたとき、画面へ届くものが変わっていないかを確かめる（src/ui/DESIGN.md「確認の方法」）。

旧版と新版のアプリを別々のデータフォルダで同時に起動し、模擬の LLM サーバーと Socket.IO クライアントで同じ操作をして、
届いたイベントの種類・形・順序と HTTP の応答を比べる。本物の LLM・データ・設定は使わない。ポート 18790〜18792 を使う。

    python tools/ui_wire_compare.py <旧版のフォルダ> <新版のフォルダ> <作業フォルダ>

旧版・新版のフォルダには .env を置かない（git archive で取り出したものなど）。作業フォルダに両版の記録
（old.json・new.json）・ログ・データができる。終わったら手で消してよい。違いがあれば終了コード 1。
"""

import asyncio,json,os,re,subprocess,sys,time,uuid
from pathlib import Path
import aiohttp, socketio
from aiohttp import web
OLD,NEW,ROOT=(Path(a).resolve() for a in sys.argv[1:4]); ROOT.mkdir(parents=True,exist_ok=True); LLM=18790
UID=re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')

async def llm(req):
    b=await req.json(); ms=b['messages']
    def txt(m):
        c=m.get('content') or ''
        return c if isinstance(c,str) else ' '.join(p.get('text','') for p in c if isinstance(p,dict))
    users=[txt(m) for m in ms if m['role']=='user']; last=ms[-1]; tools=b.get('tools') or []
    call=None; text='こんにちは。模擬の返答です。'; delay=0.02
    if tools and last['role']!='tool' and users and 'CHOICE' in users[-1]:
        call={'index':0,'id':'call_1','type':'function','function':{'name':'ask_user_choice','arguments':json.dumps({'question':'どちら?','choices':['A','B']})}}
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
    return type(d).__name__

class Client:
    def __init__(s,port,sid,thread=None): s.port,s.sid,s.thread,s.ev=port,sid,thread,[]; s.answer=None; s.new()
    def new(s):
        s.io=socketio.AsyncClient(reconnection=False)
        @s.io.on('*')
        async def any_(e,*a): s.ev.append((e,a[0] if a else None))
        @s.io.on('ask')
        async def ask(d):
            s.ev.append(('ask',d)); await asyncio.sleep(.3)
            return next((x for e,x in reversed(s.ev) if e=='action' and x['name']=='choice_0'),None)
    async def go(s):
        await s.io.connect(f'http://127.0.0.1:{s.port}',socketio_path='/ws/socket.io',transports=['websocket'],auth={'sessionId':s.sid,'clientType':'webapp','threadId':s.thread or '','userEnv':'{}','chatProfile':''})
        await s.io.emit('connection_successful')
    async def say(s,t):
        await s.io.emit('client_message',{'message':{'id':str(uuid.uuid4()),'threadId':'','name':'user','type':'user_message','output':t,'createdAt':'2026-01-01T00:00:00Z'},'fileReferences':[]})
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

async def run(label,cwd,port):
    env={k:v for k,v in os.environ.items() if not k.startswith(('AUTH_','CHAINLIT_','LOCOHANE_'))}
    data=ROOT/f'data_{label}_{int(time.time())}'
    env.update(COMMON_DATA_DIR=str(data),INSTANCES_DIR=str(ROOT/f'inst_{label}'),AUTH_ENABLED='false',MCP_ENABLED='false',PYTHONUTF8='1',NO_PROXY='*',
      LLM_MAIN_URL=json.dumps([{'base_url':f'http://127.0.0.1:{LLM}/v1','api_key':'x','model':'m'}]),LLM_SUB_URL='')
    log=open(ROOT/f'{label}.log','wb')
    p=subprocess.Popen([sys.executable,'-m','chainlit','run','app.py','--host','127.0.0.1','--port',str(port),'--headless'],cwd=cwd,env=env,stdout=log,stderr=log)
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
                if p.poll() is not None: raise RuntimeError(label+' exited')
                await asyncio.sleep(.25)
            c=Client(port,str(uuid.uuid4())); await c.go(); await asyncio.sleep(1.5); res['01_connect']=summarize(c.ev)
            for key,msg in (('02_text','hello'),('03_choice','CHOICE')):
                n=len(c.ev); await c.say(msg); ok=await c.until('task_end',n); res[key]=[('finished',str(ok))]+summarize(c.ev[n:])
            tid=next(d['thread_id'] for e,d in c.ev if e=='first_interaction')
            n=len(c.ev); await c.say('SLOW'); await asyncio.sleep(1.2); await c.io.disconnect(); await asyncio.sleep(.5); c.new(); m=len(c.ev); await c.go()
            await asyncio.sleep(1.2); kinds=lambda ev:[('events',','.join(sorted({e for e,_ in ev})))]
            res['04_reconnect_midturn']=kinds(c.ev[m:]); n=len(c.ev); await c.io.emit('stop'); ok=await c.until('task_end',n,8); res['05_stop']=[('finished',str(ok))]+kinds(c.ev[n:])
            await c.io.disconnect()
            r=Client(port,str(uuid.uuid4()),tid); await r.go(); ok=await r.until('resume_thread',0,8); res['06_resume']=[('finished',str(ok))]+kinds(r.ev)
            th=next((d for e,d in r.ev if e=='resume_thread'),{}); res['07_resumed_steps']=[('step',f"{s['type']}|{s['name']}") for s in th.get('steps',[])]
            for path in ('/','/project/settings?language=ja','/user','/auth/config','/locohane/version','/locohane/ui-config','/locohane/threads',f'/locohane/threads/{tid}','/locohane/threads/generating','/project/translations?language=ja','/no/such/page','/public/custom.css'):
                res['http '+path.replace(tid,'<tid>')]=[await get(path)]
            f=aiohttp.FormData(); f.add_field('file',b'abc',filename='a.txt',content_type='text/plain'); res['http upload']=[await get(f'/project/file?session_id={r.sid}','POST',data=f)]
            await r.io.disconnect()
    finally:
        p.terminate(); p.wait(20); log.close()
    return res

async def main():
    a=web.Application(client_max_size=2**26); a.router.add_post('/v1/chat/completions',llm); a.router.add_get('/{x:.*}',lambda r:web.json_response({'data':[{'id':'m'}]}))
    rn=web.AppRunner(a); await rn.setup(); await web.TCPSite(rn,'127.0.0.1',LLM).start()
    t=time.time(); old,new=await asyncio.gather(run('old',OLD,18791),run('new',NEW,18792))
    (ROOT/'old.json').write_text(json.dumps(old,ensure_ascii=False,indent=1),encoding='utf-8'); (ROOT/'new.json').write_text(json.dumps(new,ensure_ascii=False,indent=1),encoding='utf-8')
    diff=0
    for k in old:
        o,n=[[tuple(x) for x in v[k]] for v in (old,new)]; same=(sorted(o)==sorted(n)) if k=='03_choice' else o==n
        print('SAME' if same else 'DIFF',k,len(old[k]),'|',' '.join(str(x[0]) if k[0]=='0' and k[1] in '123' else '='.join(map(str,x))[:110] for x in old[k][:14])[:330])
        diff+=not same
        if not same: print('   new:',' '.join('='.join(map(str,x))[:110] for x in new[k][:14])[:400])
    print('sec',round(time.time()-t)); return 1 if diff else 0
if __name__=='__main__': sys.exit(asyncio.run(main()))
