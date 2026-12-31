import re
import time

from fastapi.testclient import TestClient
import pytest

from app import api,db,service
from app.models import Listing,Watch
from app.web import app


def add(number,cents,watch=None,at=None,**fields):
    now=time.time() if at is None else at
    listing=Listing(source='vinted',external_id=str(number),url=f'https://www.vinted.fr/items/{number}',title='Astro Bot PS5',item_cents=cents,description='private seller text',location='Lyon',**fields)
    watch=watch or Watch(name='Astro Bot',max_cents=4000)
    with db.connect() as conn:
        admin=conn.execute("SELECT id FROM users WHERE username='admin'").fetchone()[0]
        watch_id=conn.execute('INSERT INTO watches(owner_id,data,next_at,created_at) VALUES(?,?,0,0)',(admin,watch.model_dump_json())).lastrowid
        listing_id=db.put_listing(conn,listing,now)
        service.evaluate(conn,watch_id,watch,listing_id,listing,now)
    return listing_id

def admin():
    with db.connect() as conn:return conn.execute("SELECT id FROM users WHERE username='admin'").fetchone()[0]

def get(key,path='/api/deals'):
    with TestClient(app,follow_redirects=False) as client:return client.get(path,headers={'Authorization':f'Bearer {key}'})

@pytest.fixture
def key(monkeypatch):
    monkeypatch.delenv('APP_AUTH_DISABLED_FOR_TESTS',raising=False)
    return api.new_key(admin())

def test_key_is_required_and_opens_nothing_else(key):
    assert get('').status_code==401 and get('wrong').status_code==401
    assert get(key,'/deals').headers['location']=='/login'
    with TestClient(app,follow_redirects=False) as client:
        assert client.get('/api/deals').status_code==401
        assert client.get('/api/deals',headers={'Authorization':'Bearer é'.encode()}).status_code==401

def test_only_the_hash_is_stored_and_a_new_key_stops_the_old_one(key):
    with db.connect() as conn:assert key not in str(db.user_settings(conn,admin()))
    newer=api.new_key(admin())
    assert get(key).status_code==401 and get(newer).status_code==200

def test_a_disabled_account_loses_access(key):
    with db.connect() as conn:conn.execute('UPDATE users SET active=0')
    assert get(key).status_code==401

def test_settings_show_the_key_once_and_can_disconnect():
    with TestClient(app) as client:
        token=re.search(r'name="csrf" value="([^"]+)"',client.get('/settings').text).group(1)
        assert client.post('/settings/agent-key',data={'csrf':'wrong'}).status_code==403
        page=client.post('/settings/agent-key',data={'csrf':token}).text
        key=re.search(r'readonly value="([\w-]{43})"',page).group(1)
        assert get(key).status_code==200
        assert key not in client.get('/settings').text
        client.post('/settings/agent-key',data={'csrf':token,'remove':'1'})
    assert get(key).status_code==401

def test_lists_fresh_qualified_deals_once_and_cheapest_first(key):
    dear=add(1,3500);cheap=add(2,2000)
    add(1,3500,Watch(name='Astro Bot',max_cents=3600))
    add(3,9000);add(4,1000,at=time.time()-22000)
    add(5,1500,Watch(name='Astro Bot',max_cents=4000,active=False))
    response=get(key)
    assert [d['id'] for d in response.json()['deals']]==[f'deal-{cheap}',f'deal-{dear}']
    assert response.json()['deals'][0]['price_cents']==2000
    assert 'private seller text' not in response.text and 'Lyon' not in response.text

def test_each_key_reads_its_own_account(key):
    add(1,2000)
    with db.connect() as conn:other=conn.execute("INSERT INTO users(username,password_hash,created_at) VALUES('other','x',0)").lastrowid
    assert len(get(key).json()['deals'])==1
    assert get(api.new_key(other)).json()=={'deals':[]}

def test_hidden_deals_stay_hidden(key):
    add(1,2000)
    with db.connect() as conn:conn.execute('UPDATE matches SET hidden=1')
    assert get(key).json()=={'deals':[]}
