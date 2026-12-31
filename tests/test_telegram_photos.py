import json
import time

import httpx
import pytest

from app import db, service
from app.models import Listing, Watch

PHOTO='https://images1.vinted.net/t/1/310x430/1.webp'
TEXT='Deals Watcher\nDyson V8\nhttps://www.vinted.fr/items/1'

@pytest.fixture
def telegram(monkeypatch):
    calls=[];answers=[]
    def respond(request):
        calls.append((request.url.path.rsplit('/',1)[1],json.loads(request.content)))
        status=answers.pop(0) if answers else 200
        if status=='down':raise httpx.ReadTimeout('slow')
        return httpx.Response(status,json={'ok':status==200,**({'parameters':{'retry_after':90}} if status==429 else {})})
    real=httpx.Client
    monkeypatch.setattr(service.httpx,'Client',lambda **kw:real(transport=httpx.MockTransport(respond),**kw))
    return calls,answers

def test_alert_is_a_photo_with_the_details_under_it(telegram):
    calls,_=telegram
    assert service.send_telegram('t','42',TEXT,PHOTO)[0]
    assert calls==[('sendPhoto',{'chat_id':'42','photo':PHOTO,'caption':TEXT})]

def test_refused_photo_still_delivers_the_alert_once(telegram):
    calls,answers=telegram;answers+=[400,200]
    assert service.send_telegram('t','42',TEXT,PHOTO)[0]
    assert [name for name,_ in calls]==['sendPhoto','sendMessage'] and calls[1][1]['text']==TEXT

@pytest.mark.parametrize('answer,wait',[(429,90),(500,60),(403,60),('down',60)])
def test_other_failures_wait_for_the_normal_retry(telegram,answer,wait):
    calls,answers=telegram;answers.append(answer)
    ok,_,retry=service.send_telegram('t','42',TEXT,PHOTO)
    assert (ok,retry,len(calls))==(False,wait,1)

def test_messages_without_a_photo_are_unchanged(telegram):
    calls,_=telegram;service.send_telegram('t','42',TEXT)
    assert calls==[('sendMessage',{'chat_id':'42','text':TEXT,'link_preview_options':{'is_disabled':True}})]

def test_long_caption_keeps_the_whole_link():
    link='https://www.vinted.fr/items/1'
    short=service.caption('x'*3000+'\n'+link)
    assert len(short)<=1000 and short.endswith('…\n'+link)
    assert service.caption('x'*300+'\nhttps://'+'y'*1500)==''

@pytest.mark.parametrize('image,expected',[(PHOTO,(PHOTO,)),('',()),('https://evil.test/a.jpg',())])
def test_queued_alert_carries_the_listing_photo(image,expected):
    now=time.time();sent=[]
    with db.connect() as conn:
        db.user_setting(conn,1,'telegram_token','1:x');db.user_setting(conn,1,'telegram_chat','42')
        conn.execute('INSERT INTO watches(owner_id,data,next_at,created_at) VALUES(1,?,0,0)',(Watch(kind='product',name='Dyson V8',max_cents=20000).model_dump_json(),))
        db.put_listing(conn,Listing(source='vinted',external_id='1',url='https://www.vinted.fr/items/1',title='Dyson V8',item_cents=9000,provenance='x',image=image),now)
        service.reevaluate_watch(conn,1,now)
    service.deliver(now,sender=lambda token,chat,message,*photo:sent.append(photo) or (True,'',0))
    assert sent==[expected]

def test_settings_test_message_shows_the_latest_deal_photo(monkeypatch):
    import re
    from fastapi.testclient import TestClient
    from app.web import app
    sent=[];now=time.time()
    monkeypatch.setattr(service,'send_telegram',lambda token,chat,message,*photo:sent.append(photo) or (True,'Delivered.',0))
    with db.connect() as conn:
        db.user_setting(conn,1,'telegram_token','1:x');db.user_setting(conn,1,'telegram_chat','42')
        conn.execute('INSERT INTO watches(owner_id,data,next_at,created_at) VALUES(1,?,0,0)',(Watch(kind='product',name='Dyson V8',max_cents=20000).model_dump_json(),))
        db.put_listing(conn,Listing(source='vinted',external_id='1',url='https://www.vinted.fr/items/1',title='Dyson V8',item_cents=9000,provenance='x',image=PHOTO),now)
        service.reevaluate_watch(conn,1,now)
    with TestClient(app) as client:
        token=re.search(r'name="csrf" value="([^"]+)"',client.get('/settings').text)[1]
        assert 'Delivered.' in client.post('/settings/test',data={'csrf':token}).text
    assert sent==[(PHOTO,)]
