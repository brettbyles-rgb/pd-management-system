"""Local administrator login; public explorer access stays separate."""
import hashlib
import hmac
import secrets
import time
from pathlib import Path
from urllib.parse import urlsplit
from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse


def install_login(app, settings, connect, public_paths, public_write_paths=frozenset()):
    if settings.admin_dummy_login and (settings.environment not in {'development','test'} or settings.host not in {'127.0.0.1','localhost','::1'}):
        raise ValueError('Dummy login is available only for local development.')
    sessions = {}
    attempts = {}
    cookie = 'pd_admin_session'

    def account_exists(c):
        return bool(settings.admin_username and settings.admin_password) or bool(c.execute('SELECT 1 FROM admin_accounts LIMIT 1').fetchone())

    @app.middleware('http')
    async def authentication(request: Request, call_next):
        path=request.url.path
        token=request.cookies.get(cookie, '')
        session=sessions.get(token)
        if session and session[1] <= time.time():
            sessions.pop(token,None);session=None
        request.state.admin_actor=session[0] if session else None
        open_route=path in {'/login','/api/login','/api/login/setup'} or (request.method=='GET' and path in public_paths) or (request.method=='POST' and path in public_write_paths)
        if not open_route and not session:
            return JSONResponse({'error':'Please sign in to continue.'},401) if path.startswith('/api/') else RedirectResponse('/login',303)
        if request.method not in {'GET','HEAD','OPTIONS'}:
            origin=request.headers.get('origin')
            if (origin and origin!=str(request.base_url).rstrip('/')) or request.headers.get('sec-fetch-site')=='cross-site':
                return JSONResponse({'error':'Cross-site request rejected'},403)
        response=await call_next(request)
        if path not in public_paths: response.headers['Cache-Control']='no-store'
        return response

    @app.get('/login')
    def login_page(request: Request):
        if settings.admin_dummy_login:
            return HTMLResponse(Path(__file__).with_name('templates').joinpath('admin_dummy_login.html').read_text(encoding='utf-8'))
        with connect(settings) as c: setup=not account_exists(c)
        html=Path(__file__).with_name('templates').joinpath('admin_login.html').read_text(encoding='utf-8')
        return HTMLResponse(html.replace('__SETUP__','true' if setup else 'false'))

    async def sign_in(request, setup):
        address=request.client.host if request.client else ''
        recent=[t for t in attempts.get(address,[]) if t>time.time()-60]
        attempts[address]=recent
        if len(recent)>=5: return JSONResponse({'error':'Too many attempts. Try again in a minute.'},429)
        recent.append(time.time())
        payload=await request.json()
        if not isinstance(payload,dict): return JSONResponse({'error':'Invalid login'},400)
        username=str(payload.get('username','')).strip();password=str(payload.get('password',''))
        if len(username)>100 or len(password)>1024:return JSONResponse({'error':'Invalid login'},400)
        with connect(settings) as c:
            if setup:
                # First-account creation is available only on this machine.
                local=address in {'127.0.0.1','::1'} and request.url.hostname in {'127.0.0.1','localhost','::1'}
                if not local and not (settings.environment=='test' and address=='testclient'):
                    return JSONResponse({'error':'Initial setup must be completed on the local machine.'},403)
                c.execute('BEGIN IMMEDIATE')
                if account_exists(c):return JSONResponse({'error':'An administrator already exists. Sign in instead.'},409)
                if not username or len(password)<12:return JSONResponse({'error':'Enter a username and a password of at least 12 characters.'},400)
                salt=secrets.token_hex(16)
                hashed=hashlib.pbkdf2_hmac('sha256',password.encode(),salt.encode(),600000).hex()
                c.execute('INSERT INTO admin_accounts(username,salt,password_hash) VALUES(?,?,?)',(username,salt,hashed))
                c.commit()
            else:
                row=c.execute('SELECT * FROM admin_accounts WHERE username=?',(username,)).fetchone()
                if settings.admin_username and settings.admin_password:
                    valid=hmac.compare_digest(username,settings.admin_username) and hmac.compare_digest(password,settings.admin_password)
                else:
                    salt=row['salt'] if row else 'no-account'
                    hashed=hashlib.pbkdf2_hmac('sha256',password.encode(),salt.encode(),600000).hex()
                    valid=bool(row) and hmac.compare_digest(hashed,row['password_hash'])
                if not valid:return JSONResponse({'error':'Username or password is incorrect.'},401)
        attempts.pop(address,None)
        return session_response(username,request)

    def session_response(username,request):
        token=secrets.token_urlsafe(32);sessions[token]=(username,time.time()+8*3600)
        response=JSONResponse({'ok':True})
        response.set_cookie(cookie,token,httponly=True,samesite='strict',secure=request.url.scheme=='https',max_age=8*3600)
        return response

    @app.post('/api/login')
    async def login(request: Request):
        if settings.admin_dummy_login:
            local=request.client and request.client.host in {'127.0.0.1','::1'}
            if not local and not settings.environment=='test':
                return JSONResponse({'error':'Local testing only'},403)
            return session_response('Local tester (dummy login)',request)
        return await sign_in(request,False)

    @app.post('/api/login/setup')
    async def setup(request: Request): return await sign_in(request,True)

    @app.post('/logout')
    def logout(request: Request):
        sessions.pop(request.cookies.get(cookie,''),None)
        response=RedirectResponse('/login',303);response.delete_cookie(cookie);return response
