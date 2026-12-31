from contextlib import asynccontextmanager
from datetime import datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import time
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo

from fastapi import BackgroundTasks, FastAPI, Request, HTTPException
from fastapi.responses import RedirectResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from starlette.middleware.sessions import SessionMiddleware

from . import api, db, feed, recovery, service, sources
from .models import Watch, Listing, SOURCES, CENTRES, PHOTO_CSP, cents, photo_url

ROOT=Path(__file__).parent
db.init()
with db.connect() as conn:
    config=db.settings(conn)
    if not config.get('session_key'):
        db.setting(conn,'session_key',secrets.token_hex(32))
    SECRET=db.settings(conn)['session_key']

app=FastAPI(title='Deals Watcher',docs_url=None,redoc_url=None,openapi_url=None)
app.include_router(api.router)
app.mount('/static',StaticFiles(directory=ROOT/'static'),name='static')
templates=Jinja2Templates(directory=ROOT/'templates')
templates.env.filters['money']=service.money
def date(value):
    if value is None:return 'Not yet'
    return datetime.fromtimestamp(float(value),ZoneInfo('Europe/Paris')).strftime('%d %b · %H:%M')
templates.env.filters['date']=date
def ago(value):
    if value is None:return 'never'
    seconds=max(0,time.time()-float(value))
    if seconds<60:return 'just now'
    for size,unit in ((86400,'d'),(3600,'h'),(60,'m')):
        if seconds>=size:return f'{int(seconds//size)}{unit} ago'
templates.env.filters['ago']=ago
templates.env.filters['site']=lambda value:feed.NAMES.get(value,value.title())

def current_user(request):
    user_id=request.session.get('user_id')
    if not user_id and os.environ.get('APP_AUTH_DISABLED_FOR_TESTS'):
        with db.connect() as conn:
            row=conn.execute("SELECT id,username,role,must_change_password,active FROM users WHERE role='admin' ORDER BY id LIMIT 1").fetchone()
            return dict(row) if row else None
    if not user_id:return None
    with db.connect() as conn:
        row=conn.execute('SELECT id,username,role,must_change_password,active,session_version FROM users WHERE id=?',(user_id,)).fetchone()
        if not row or not row['active'] or request.session.get('session_version')!=row['session_version']:return None
        return dict(row)

@app.middleware('http')
async def require_account(request,call_next):
    path=request.url.path
    # The API checks its own key.
    public=path.startswith('/static/') or path.startswith('/health/') or path in ('/login','/forgot-password','/reset-password','/api/deals')
    if not public and not os.environ.get('APP_AUTH_DISABLED_FOR_TESTS'):
        user=current_user(request)
        if not user:
            # Visitors get the welcome page; every other page asks them to sign in.
            return await call_next(request) if path=='/' else redirect('/login')
        if user['must_change_password'] and path not in ('/account/password','/logout'):
            return redirect('/account/password','Change the temporary admin password to continue.')
    return await call_next(request)

async def form(request):
    data=await request.form()
    expected=request.session.get('csrf','')
    if not expected or not secrets.compare_digest(str(data.get('csrf','')),expected):
        raise HTTPException(403,'Form expired. Reload the page and try again.')
    return data

def redirect(path,message=''):
    return RedirectResponse(path+('?' + urlencode({'message':message}) if message else ''),status_code=303)

@app.middleware('http')
async def security_headers(request,call_next):
    response=await call_next(request)
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['Referrer-Policy']='no-referrer'
    response.headers['X-Frame-Options']='DENY'
    response.headers['Content-Security-Policy']="default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' "+PHOTO_CSP+"; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    response.headers['Cache-Control']='no-store'
    return response

# Session middleware must wrap the account gate so it populates request.session first.
app.add_middleware(SessionMiddleware,secret_key=SECRET,same_site='strict',https_only=os.environ.get('COOKIE_SECURE','false').lower()=='true',max_age=43200)

def render(request,template,**context):
    if 'csrf' not in request.session:request.session['csrf']=secrets.token_hex(24)
    with db.connect() as conn:
        cfg=db.settings(conn)
        heartbeat=float(cfg.get('worker_heartbeat',0))
        user=current_user(request)
        watch_count=conn.execute('SELECT count(*) FROM watches WHERE owner_id=?',(user['id'],)).fetchone()[0] if user else 0
    base={'request':request,'csrf':request.session['csrf'],'page':request.url.path,'message':request.query_params.get('message',''),'worker_ok':time.time()-heartbeat<90,'sources_names':SOURCES,'centres':CENTRES,'user':user,'now':time.time(),'watch_count':watch_count,'checking':cfg.get('manual_check_running')=='1' or cfg.get('manual_check_requested')=='1'}
    return templates.TemplateResponse(request=request,name=template,context={**base,**context})

@app.get('/health/live')
def live():return {'status':'ok','version':'0.1.0'}

@app.get('/health/ready')
def ready():
    with db.connect() as conn:conn.execute('SELECT 1').fetchone()
    return {'database':'ok'}

@app.get('/health/worker')
def worker_health():
    with db.connect() as conn:heartbeat=float(db.settings(conn).get('worker_heartbeat',0))
    if time.time()-heartbeat>90:raise HTTPException(503,'Worker heartbeat stale.')
    return {'worker':'ok'}

@app.get('/login')
def login_page(request:Request):
    if current_user(request):return redirect('/account/password' if current_user(request)['must_change_password'] else '/')
    request.session.setdefault('csrf',secrets.token_hex(24))
    return templates.TemplateResponse(request=request,name='login.html',context={'request':request,'csrf':request.session['csrf'],'message':request.query_params.get('message',''),'recovery':recovery.enabled()})

@app.post('/login')
async def login(request:Request):
    data=await request.form()
    if not hmac.compare_digest(str(data.get('csrf','')),request.session.get('csrf','missing')):raise HTTPException(403)
    username=str(data.get('username','')).strip()
    with db.connect() as conn:
        cfg=db.settings(conn)
        if float(cfg.get('login_retry_at',0))>time.time():return redirect('/login','Please wait before trying again.')
        user=conn.execute('SELECT * FROM users WHERE username=? COLLATE NOCASE',(username,)).fetchone()
        if not user or not user['active'] or not db.check_password(str(data.get('password','')),user['password_hash']):
            failures=int(cfg.get('login_failures',0))+1
            db.setting(conn,'login_failures',failures)
            db.setting(conn,'login_retry_at',time.time()+min(300,2**min(failures,8)))
            return redirect('/login','Password incorrect.')
        db.setting(conn,'login_failures',0);db.setting(conn,'login_retry_at',0)
    request.session.clear();request.session['user_id']=user['id'];request.session['session_version']=user['session_version'];request.session['csrf']=secrets.token_hex(24)
    return redirect('/account/password' if user['must_change_password'] else '/')

def account_page(request,name):
    request.session.setdefault('csrf',secrets.token_hex(24))
    return templates.TemplateResponse(request=request,name=name,context={'request':request,'csrf':request.session['csrf'],'message':request.query_params.get('message','')})

@app.get('/forgot-password')
def forgot_page(request:Request):
    return account_page(request,'forgot.html') if recovery.enabled() else redirect('/login','Password recovery is not configured on this server.')

@app.post('/forgot-password')
async def forgot(request:Request,background:BackgroundTasks):
    data=await form(request)
    background.add_task(recovery.request_link,str(data.get('identifier',''))[:254])
    # The same answer for every name: it must not reveal which accounts exist.
    return account_message('/login','If this account can be recovered, a link is on its way. It works for 30 minutes.',background)

def account_message(path,message,background):
    response=redirect(path,message);response.background=background
    return response

@app.get('/reset-password')
def reset_page(request:Request):return account_page(request,'reset.html')

@app.post('/reset-password')
async def reset_password(request:Request):
    data=await form(request);password=str(data.get('password',''))
    if len(password)<12 or password!=str(data.get('confirm','')):return redirect('/reset-password','Passwords must match and have at least 12 characters. Open the link again.')
    if not recovery.reset(str(data.get('token','')),password):return redirect('/reset-password','This link has expired or was already used.')
    request.session.clear()
    return redirect('/login','Password changed. Sign in with your new password.')

@app.post('/logout')
async def logout(request:Request):
    await form(request);request.session.clear();return redirect('/login')

@app.get('/account/password')
def password_page(request:Request):
    user=current_user(request)
    return render(request,'password.html',must_change=bool(user['must_change_password']))

@app.post('/account/password')
async def password_change(request:Request):
    data=await form(request);user=current_user(request)
    password=str(data.get('password',''));confirm=str(data.get('confirm',''))
    if len(password)<12 or password!=confirm:return redirect('/account/password','Use a matching password with at least 12 characters.')
    with db.connect() as conn:
        conn.execute('UPDATE users SET password_hash=?,must_change_password=0,session_version=session_version+1 WHERE id=?',(db.hash_password(password),user['id']))
        recovery.forget_links(conn,user['id'])
        version=conn.execute('SELECT session_version FROM users WHERE id=?',(user['id'],)).fetchone()[0]
    request.session.clear();request.session['user_id']=user['id'];request.session['session_version']=version;request.session['csrf']=secrets.token_hex(24)
    return redirect('/','Password updated.')

@app.get('/admin/users')
def users_page(request:Request):
    user=current_user(request)
    if user['role']!='admin':raise HTTPException(403,'Admin account required.')
    with db.connect() as conn:users=list(conn.execute('SELECT id,username,role,active,must_change_password,created_at FROM users ORDER BY id'))
    return render(request,'users.html',users=users)

@app.post('/admin/users/create')
async def user_create(request:Request):
    user=current_user(request)
    if user['role']!='admin':raise HTTPException(403,'Admin account required.')
    data=await form(request);username=str(data.get('username','')).strip();password=str(data.get('password',''))
    if len(username)<3 or len(username)>64 or not username.replace('_','').replace('-','').isalnum() or len(password)<12:
        return redirect('/admin/users','Use a 3–64 character username and temporary password of at least 12 characters.')
    try:
        with db.connect() as conn:conn.execute('INSERT INTO users(username,password_hash,role,active,must_change_password,created_at) VALUES(?,?,\'user\',1,1,?)',(username,db.hash_password(password),time.time()))
    except Exception:return redirect('/admin/users','That username already exists or could not be created.')
    return redirect('/admin/users','Account created. Share the temporary password securely.')

@app.post('/admin/users/{target_id}/toggle')
async def user_toggle(request:Request,target_id:int):
    user=current_user(request)
    if user['role']!='admin':raise HTTPException(403,'Admin account required.')
    await form(request)
    with db.connect() as conn:
        target=conn.execute('SELECT role,active FROM users WHERE id=?',(target_id,)).fetchone()
        if not target:raise HTTPException(404)
        if target_id==user['id'] or target['role']=='admin':return redirect('/admin/users','Admin access cannot be disabled here.')
        conn.execute('UPDATE users SET active=?,session_version=session_version+1 WHERE id=?',(0 if target['active'] else 1,target_id))
    return redirect('/admin/users','Account status updated.')

@app.post('/admin/users/{target_id}/reset-password')
async def user_reset_password(request:Request,target_id:int):
    user=current_user(request)
    if user['role']!='admin':raise HTTPException(403,'Admin account required.')
    data=await form(request);password=str(data.get('password',''))
    if len(password)<12:return redirect('/admin/users','Temporary password must have at least 12 characters.')
    with db.connect() as conn:
        target=conn.execute('SELECT role FROM users WHERE id=?',(target_id,)).fetchone()
        if not target:raise HTTPException(404)
        if target['role']=='admin':return redirect('/admin/users','Use the account page to change an admin password.')
        conn.execute('UPDATE users SET password_hash=?,must_change_password=1,session_version=session_version+1 WHERE id=?',(db.hash_password(password),target_id))
    return redirect('/admin/users','Password reset. The user must change it at next login.')

def deals_page(request):
    user=current_user(request);now=time.time()
    with db.connect() as conn:
        result=feed.deals(conn,user['id'],request.query_params,now)
        token,chat=service.telegram_credentials(conn,user['id'])
        context=dict(headline=feed.headline(conn,user['id'],now),health=feed.source_health(conn),telegram_ready=bool(token and chat),
            watches=[{'id':r['id'],'name':json.loads(r['data'])['name']} for r in conn.execute('SELECT id,data FROM watches WHERE owner_id=? ORDER BY id',(user['id'],))])
    def link(**changes):
        query={k:v for k,v in {**result['chosen'],**changes}.items() if v and v!='all' and (k,v) not in (('sort','newest'),('page',1))}
        return '/'+('?'+urlencode(query) if query else '')
    return render(request,'deals.html',**{**context,**result,'link':link,'page':'/'})

@app.get('/')
def home(request:Request):
    return deals_page(request) if current_user(request) else account_page(request,'welcome.html')

@app.get('/deals')
def deals(request:Request):return deals_page(request)

@app.get('/status')
def status(request:Request):
    """Asked by an open page every 30 seconds: is a check running, and what is new since it loaded?"""
    user=current_user(request)
    try:since=float(request.query_params.get('since','0'))
    except ValueError:since=time.time()
    with db.connect() as conn:
        cfg=db.settings(conn)
        new=conn.execute("SELECT count(*) FROM matches m JOIN watches w ON w.id=m.watch_id JOIN listings l ON l.id=m.listing_id WHERE w.owner_id=? AND m.hidden=0 AND m.state='qualified' AND l.first_at>?",(user['id'],since)).fetchone()[0]
    return {'checking':cfg.get('manual_check_running')=='1' or cfg.get('manual_check_requested')=='1','online':time.time()-float(cfg.get('worker_heartbeat',0))<90,'new':new}

@app.get('/watches')
def watches_page(request:Request):
    with db.connect() as conn:watches=feed.watchlist(conn,current_user(request)['id'])
    return render(request,'watches.html',watches=watches)

def local_input(stamp,zone):
    return datetime.fromtimestamp(stamp,ZoneInfo(zone)).strftime('%Y-%m-%dT%H:%M') if stamp is not None else ''

@app.get('/watches/new')
def new_watch(request:Request):
    user=current_user(request)
    with db.connect() as conn:
        cfg=db.user_settings(conn,user['id']);token,chat=service.telegram_credentials(conn,user['id'])
    watch=Watch(kind='product',name='New watch',max_cents=5000,interval_minutes=int(cfg['default_interval']),timezone=cfg['timezone']).model_dump()
    watch['name']=''
    return render(request,'watch.html',watch=watch,watch_id=None,start_value='',end_value='',telegram_ready=bool(token and chat))

@app.get('/watches/{watch_id}/edit')
def edit_watch(request:Request,watch_id:int):
    user=current_user(request)
    with db.connect() as conn:
        row=conn.execute('SELECT data FROM watches WHERE id=? AND owner_id=?',(watch_id,user['id'])).fetchone()
        token,chat=service.telegram_credentials(conn,user['id'])
    if not row:raise HTTPException(404)
    watch=json.loads(row['data'])
    return render(request,'watch.html',watch=watch,watch_id=watch_id,start_value=local_input(watch['start_at'],watch['timezone']),end_value=local_input(watch['end_at'],watch['timezone']),telegram_ready=bool(token and chat))

def timestamp(value,zone):
    if not value:return None
    local=datetime.fromisoformat(value)
    if local.tzinfo:raise ValueError('Enter a local date and time.')
    zoned=local.replace(tzinfo=ZoneInfo(zone),fold=0)
    # Reject nonexistent DST times rather than silently changing them.
    if datetime.fromtimestamp(zoned.timestamp(),ZoneInfo(zone)).replace(tzinfo=None)!=local:
        raise ValueError('This local time does not exist due to daylight saving. Choose another time.')
    return zoned.timestamp()

def watch_from_form(data):
    zone=str(data.get('timezone','Europe/Paris'))
    return Watch(kind=str(data.get('kind','ps5-game')),min_cents=cents(str(data.get('min_price') or '0')),qualification=str(data.get('qualification','name-price')),name=data['name'],aliases=[s.strip() for s in str(data.get('aliases','')).split(',') if s.strip()],excluded=[s.strip() for s in str(data.get('excluded','')).split(',') if s.strip()],edition=str(data.get('edition','')),language=str(data.get('language','')),max_cents=cents(str(data['budget'])),basis=data['basis'],condition=data['condition'],sources=data.getlist('sources'),delivery='delivery' in data,pickup='pickup' in data,centres=data.getlist('centres'),radius_km=int(data['radius_km']),interval_minutes=int(data['interval_minutes']),timezone=zone,start_at=timestamp(str(data.get('start_at','')),zone),end_at=timestamp(str(data.get('end_at','')),zone),checking_start=data['checking_start'],checking_end=data['checking_end'],ps4_upgrade='ps4_upgrade' in data,bundles='bundles' in data,notify_drops='notify_drops' in data,active='active' in data)

@app.post('/watches/save')
async def save_watch(request:Request):
    data=await form(request);user=current_user(request)
    watch_id=int(data['watch_id']) if data.get('watch_id') else None
    try:watch=watch_from_form(data)
    except (ValueError,KeyError,ValidationError) as exc:return redirect(f'/watches/{watch_id}/edit' if watch_id else '/watches/new','Please check the form: '+str(exc)[:250])
    now=time.time()
    with db.connect() as conn:
        if watch_id:
            if not conn.execute('SELECT 1 FROM watches WHERE id=? AND owner_id=?',(watch_id,user['id'])).fetchone():raise HTTPException(404)
            conn.execute('UPDATE watches SET data=?,next_at=? WHERE id=? AND owner_id=?',(watch.model_dump_json(),now,watch_id,user['id']))
        else:
            conn.execute('INSERT INTO watches(owner_id,data,next_at,created_at) VALUES(?,?,?,?)',(user['id'],watch.model_dump_json(),now,now))
            watch_id=conn.execute('SELECT last_insert_rowid()').fetchone()[0]
        service.reevaluate_watch(conn,watch_id,now)
    return redirect('/watches','Watch saved. The first results arrive with the next check.')

@app.post('/watches/{watch_id}/{action}')
async def watch_action(request:Request,watch_id:int,action:str):
    await form(request);user=current_user(request)
    with db.connect() as conn:
        row=conn.execute('SELECT data FROM watches WHERE id=? AND owner_id=?',(watch_id,user['id'])).fetchone()
        if not row:raise HTTPException(404)
        watch=Watch.model_validate_json(row['data'])
        if action=='delete':conn.execute('DELETE FROM watches WHERE id=?',(watch_id,))
        elif action=='duplicate':
            watch.active=False
            conn.execute('INSERT INTO watches(owner_id,data,next_at,created_at) VALUES(?,?,?,?)',(user['id'],watch.model_dump_json(),time.time(),time.time()))
        elif action in ('pause','resume'):
            watch.active=action=='resume'
            conn.execute('UPDATE watches SET data=?,next_at=? WHERE id=? AND owner_id=?',(watch.model_dump_json(),time.time(),watch_id,user['id']))
            if action=='pause':conn.execute("UPDATE events SET state='cancelled',last_error='Watch paused.' WHERE watch_id=? AND state='pending'",(watch_id,))
        else:raise HTTPException(404)
    return redirect('/watches',{'delete':'Watch deleted.','duplicate':'Copy created. It is paused until you turn it on.','pause':'Watch paused.','resume':'Watch turned on.'}[action])

@app.post('/check-now')
async def check_now(request:Request):
    await form(request);now=time.time()
    with db.connect() as conn:
        config=db.settings(conn)
        if config.get('manual_check_running')=='1' or config.get('manual_check_requested')=='1':
            return redirect('/','A check is already running.')
        db.setting(conn,'last_manual_check',now)
        db.setting(conn,'manual_check_requested',1)
    return redirect('/','Checking all your sites now. This can take a few minutes.')

@app.post('/deals/{watch_id}/{listing_id}/hide')
async def hide(request:Request,watch_id:int,listing_id:int):
    await form(request);user=current_user(request)
    with db.connect() as conn:conn.execute('UPDATE matches SET hidden=1 WHERE watch_id=? AND listing_id=? AND EXISTS (SELECT 1 FROM watches WHERE id=? AND owner_id=?)',(watch_id,listing_id,watch_id,user['id']))
    return redirect('/','Deal hidden.')

@app.get('/sources')
def source_page(request:Request):
    with db.connect() as conn:rows=feed.source_health(conn)
    return render(request,'sources.html',rows=rows,minimums=sources.MIN_INTERVAL,urls={'dealabs':'https://www.dealabs.com/','leboncoin':'https://www.leboncoin.fr/','vinted':'https://www.vinted.fr/','easycash':sources.URLS['easycash']})

@app.post('/sources/{source}/toggle')
async def source_toggle(request:Request,source:str):
    if current_user(request)['role']!='admin':raise HTTPException(403,'Admin account required.')
    await form(request)
    if source not in sources.URLS:return redirect('/sources','This source only supports native alerts/manual entry.')
    with db.connect() as conn:conn.execute('UPDATE sources SET enabled=1-enabled WHERE id=?',(source,))
    return redirect('/sources','Site setting saved.')

@app.get('/activity')
def activity(request:Request):
    user=current_user(request)
    day_ago=time.time()-86400
    with db.connect() as conn:
        runs=list(conn.execute('SELECT * FROM runs ORDER BY id DESC LIMIT 50'))
        events=list(conn.execute('SELECT e.*,json_extract(w.data,\'$.name\') name FROM events e JOIN watches w ON w.id=e.watch_id WHERE w.owner_id=? ORDER BY e.id DESC LIMIT 50',(user['id'],)))
        raw_stats=list(conn.execute("""SELECT source,count(*) checks,
            sum(CASE WHEN status IN ('verified working','experimental') THEN 1 ELSE 0 END) successful,
            sum(CASE WHEN status IN ('verified working','experimental') AND count=0 THEN 1 ELSE 0 END) empty
            FROM runs WHERE ended_at IS NOT NULL AND started_at>=? GROUP BY source ORDER BY source""",(day_ago,)))
        delivery_stats={r['state']:r['n'] for r in conn.execute("""SELECT state,count(*) n FROM events e JOIN watches w ON w.id=e.watch_id
            WHERE w.owner_id=? AND e.created_at>=? GROUP BY state""",(user['id'],day_ago))}
    check_stats=[]
    for row in raw_stats:
        checks=int(row['checks']);successful=int(row['successful'] or 0)
        check_stats.append({**dict(row),'checks':checks,'successful':successful,'empty':int(row['empty'] or 0),
            'issues':checks-successful,'rate':round(successful*100/checks) if checks else 0})
    return render(request,'activity.html',runs=runs,events=events,check_stats=check_stats,delivery_stats=delivery_stats)

@app.get('/settings')
def settings_page(request:Request):return show_settings(request)

def show_settings(request,agent_key=''):
    user=current_user(request)
    with db.connect() as conn:
        cfg=db.user_settings(conn,user['id']);token,chat=service.telegram_credentials(conn,user['id'])
        configured=db.user_settings(conn,user['id']);recovery_email=recovery.email_for(conn,user)
    safe={k:v for k,v in cfg.items() if k in ('timezone','default_interval','quiet_start','quiet_end','retention_days')}
    env_fallback=user['role']=='admin' and not configured.get('telegram_token') and not configured.get('telegram_chat') and bool(os.environ.get('TELEGRAM_BOT_TOKEN') and os.environ.get('TELEGRAM_CHAT_ID'))
    return render(request,'settings.html',config=safe,telegram_ready=bool(token and chat),env_telegram=env_fallback,recovery_email=recovery_email,smtp_ready=recovery.smtp_ready(),agent_connected=api.KEY in configured,agent_key=agent_key,app_url=recovery.public_url() or str(request.base_url).rstrip('/'),page='/settings')

@app.post('/settings')
async def settings_save(request:Request):
    data=await form(request);user=current_user(request)
    try:
        zone=str(data['timezone']);ZoneInfo(zone)
        interval=int(data['default_interval']);retention=int(data['retention_days'])
        if not 5<=interval<=10080 or not 7<=retention<=730:raise ValueError()
        start=str(data.get('quiet_start',''));end=str(data.get('quiet_end',''))
        if bool(start)!=bool(end):raise ValueError()
        for value in (start,end):
            if value:datetime.strptime(value,'%H:%M')
        token=str(data.get('telegram_token','')).strip();chat=str(data.get('telegram_chat','')).strip()
        if token and (':' not in token or any(c.isspace() for c in token)):raise ValueError()
        email=str(data.get('recovery_email','')).strip()
        if email and not recovery.valid_email(email):raise ValueError()
    except Exception:return redirect('/settings','Check timezone, intervals, quiet hours, recovery email and Telegram details.')
    with db.connect() as conn:
        for key,value in [('timezone',zone),('default_interval',interval),('retention_days',retention),('quiet_start',start),('quiet_end',end)]:db.user_setting(conn,user['id'],key,value)
        if 'recovery_email' in data:db.user_setting(conn,user['id'],'recovery_email',email)
        if token:db.user_setting(conn,user['id'],'telegram_token',token)
        if chat:db.user_setting(conn,user['id'],'telegram_chat',chat)
        if 'clear_telegram' in data:
            conn.execute("DELETE FROM user_settings WHERE user_id=? AND key IN ('telegram_token','telegram_chat')",(user['id'],))
    return redirect('/settings','Settings saved.')

@app.post('/settings/agent-key')
async def agent_key(request:Request):
    data=await form(request);user=current_user(request)
    if 'remove' in data:
        with db.connect() as conn:conn.execute('DELETE FROM user_settings WHERE user_id=? AND key=?',(user['id'],api.KEY))
        return redirect('/settings','The AI agent is disconnected.')
    # Shown in this answer only: afterwards the app keeps nothing but its hash.
    return show_settings(request,api.new_key(user['id']))

@app.post('/settings/test')
async def telegram_test(request:Request):
    await form(request);user=current_user(request)
    with db.connect() as conn:
        config=db.user_settings(conn,user['id'])
        if time.time()-float(config.get('telegram_test_at',0))<60:return redirect('/settings','Wait one minute between test messages.')
        db.user_setting(conn,user['id'],'telegram_test_at',time.time());token,chat=service.telegram_credentials(conn,user['id'])
        # The newest photo among this account's deals shows how real alerts look.
        latest=conn.execute("SELECT l.source,json_extract(l.data,'$.image') image FROM matches m JOIN listings l ON l.id=m.listing_id JOIN watches w ON w.id=m.watch_id WHERE w.owner_id=? AND m.state='qualified' AND json_extract(l.data,'$.image')!='' ORDER BY l.last_at DESC LIMIT 1",(user['id'],)).fetchone()
    photo=photo_url(latest['source'],latest['image']) if latest else ''
    success,detail,_=service.send_telegram(token,chat,'Deals Watcher · TEST notification\nYour Telegram destination is connected. This is not a deal alert.',*([photo] if photo else []))
    return redirect('/settings',detail)

@app.get('/import')
def import_page(request:Request):return render(request,'import.html')

@app.post('/import')
async def import_listing(request:Request):
    data=await form(request);user=current_user(request)
    try:
        optional=lambda key:cents(str(data[key])) if str(data.get(key,'')).strip() else None
        place=str(data.get('location','')).strip()
        lat=float(data['lat']) if str(data.get('lat','')).strip() else None
        lon=float(data['lon']) if str(data.get('lon','')).strip() else None
        source=str(data['source']);url=str(data['url']).strip()
        private_id=str(data.get('external_id','')).strip() or hashlib.sha256(url.encode()).hexdigest()
        listing=Listing(source=source,external_id=f"manual-{user['id']}-{private_id}",url=url,title=data['title'],description=str(data.get('description','')),item_cents=cents(str(data['item_price'])),shipping_cents=optional('shipping'),fees_cents=optional('fees'),pickup_fees_cents=optional('pickup_fees'),delivery='delivery' in data,pickup='pickup' in data,location=place,lat=lat,lon=lon,condition=data['condition'],platform=data['platform'],physical={'yes':True,'no':False,'unknown':None}[data['physical']],bundle='bundle' in data,price_kind=data['price_kind'],availability='confirmed' if data.get('availability')=='confirmed' else 'unverified')
    except Exception:return redirect('/import','Check the listing URL, prices, coordinates and required fields.')
    now=time.time()
    with db.connect() as conn:
        listing_id=db.put_listing(conn,listing,now,user['id'])
        for row in conn.execute('SELECT * FROM watches WHERE owner_id=?',(user['id'],)).fetchall():service.evaluate(conn,row['id'],Watch.model_validate_json(row['data']),listing_id,listing,now)
    return redirect('/','Listing saved and compared with your watches.')

@app.get('/monitoring')
def monitoring_page(request:Request):
    if current_user(request)['role']!='admin':raise HTTPException(403,'Admin account required.')
    from .monitoring import dashboard
    return render(request,'monitoring.html',**dashboard())
