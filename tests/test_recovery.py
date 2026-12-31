import re
import time

import pytest
from fastapi.testclient import TestClient

from app import db, recovery, service
from app.web import app

NEW='a-brand-new-password'

@pytest.fixture
def outbox(monkeypatch):
    monkeypatch.delenv('APP_AUTH_DISABLED_FOR_TESTS',raising=False)
    monkeypatch.setenv('PUBLIC_URL','https://deals.test/')
    monkeypatch.setenv('SMTP_USERNAME','me@example.com');monkeypatch.setenv('SMTP_PASSWORD','x')
    sent=[]
    class Smtp:
        def __init__(self,host,port,**kw):assert (host,port)==('smtp.gmail.com',587)
        def __enter__(self):return self
        def __exit__(self,*a):pass
        def starttls(self,context):self.tls=True
        def login(self,user,password):assert self.tls
        def send_message(self,message,to_addrs):sent.append((to_addrs,message.get_content()))
    monkeypatch.setattr(recovery.smtplib,'SMTP',Smtp)
    return sent

def csrf(page):return re.search(r'name="csrf" value="([^"]+)"',page.text)[1]
def link(text):return re.search(r'https://deals\.test/reset-password#(\S+)',text)[1]
def ask(client,name):return client.post('/forgot-password',data={'csrf':csrf(client.get('/forgot-password')),'identifier':name})
def use(client,token,password=NEW,confirm=None):
    return client.post('/reset-password',data={'csrf':csrf(client.get('/reset-password')),'token':token,'password':password,'confirm':confirm or password})
def login(client,password):return client.post('/login',data={'csrf':csrf(client.get('/login')),'username':'admin','password':password})

def test_full_recovery_by_email_even_after_wrong_passwords(outbox):
    with TestClient(app) as client:
        login(client,'wrong')
        assert 'Forgot password?' in client.get('/login').text
        assert 'a link is on its way' in ask(client,'Admin').text
        (to,text),=outbox
        assert to==['me@example.com'] and 'Username: admin' in text
        assert 'at least 12' in use(client,link(text),'short').text
        assert 'Password changed' in use(client,link(text)).text
        assert 'already used' in use(client,link(text),'another-password').text
        assert login(client,NEW).url.path=='/'

def test_unknown_account_gets_the_same_answer_and_no_message(outbox):
    with TestClient(app) as client:
        assert ask(client,'nobody').text.split('csrf')[0]==ask(client,'me@example.com').text.split('csrf')[0]
    assert len(outbox)==1

def test_links_expire_are_limited_and_only_the_newest_works(outbox):
    now=time.time()
    for _ in range(8):recovery.request_link('admin',now)
    assert len(outbox)==recovery.MAX_LINKS_PER_HOUR
    first,last=link(outbox[0][1]),link(outbox[-1][1])
    assert not recovery.reset(first,NEW,now) and not recovery.reset(last,NEW,now+1801) and not recovery.reset('',NEW,now)
    assert recovery.reset(last,NEW,now+60)
    with db.connect() as conn:assert last not in str([tuple(r) for r in conn.execute('SELECT value FROM user_settings')])

def test_disabled_account_cannot_use_its_link(outbox):
    recovery.request_link('admin')
    with db.connect() as conn:conn.execute('UPDATE users SET active=0')
    assert not recovery.reset(link(outbox[0][1]),NEW)

def test_telegram_works_without_email_and_hidden_without_both(outbox,monkeypatch):
    monkeypatch.delenv('SMTP_PASSWORD');messages=[]
    monkeypatch.setattr(service,'send_telegram',lambda token,chat,text:messages.append((chat,text)) or (True,'',0))
    with TestClient(app) as client:
        assert 'Forgot password?' not in client.get('/login').text
        with db.connect() as conn:
            db.user_setting(conn,1,'telegram_token','1:x');db.user_setting(conn,1,'telegram_chat','42')
        assert 'Forgot password?' in client.get('/login').text
        ask(client,'admin')
    assert not outbox and messages[0][0]=='42' and recovery.reset(link(messages[0][1]),NEW)

def test_link_ignores_the_host_header(outbox):
    with TestClient(app,base_url='https://evil.test') as client:ask(client,'admin')
    assert 'evil' not in outbox[0][1]

def test_other_users_need_their_own_address(outbox):
    with db.connect() as conn:
        conn.execute("INSERT INTO users(username,password_hash,created_at) VALUES('sam','x',0)")
        recovery_id=conn.execute("SELECT id FROM users WHERE username='sam'").fetchone()[0]
    recovery.request_link('sam');assert not outbox
    with db.connect() as conn:db.user_setting(conn,recovery_id,'recovery_email','sam@example.com')
    recovery.request_link('SAM@example.com')
    assert [to for to,_ in outbox]==[['sam@example.com']]
