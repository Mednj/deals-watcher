import time

from fastapi.testclient import TestClient
import pytest

from app import db,service
from app.models import Listing,Watch
from app.web import app

TOKEN='t'*32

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

def get(token=TOKEN):
    with TestClient(app,follow_redirects=False) as client:return client.get('/api/deals',headers={'Authorization':f'Bearer {token}'})

@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv('DEALS_API_TOKEN',TOKEN)
    monkeypatch.delenv('APP_AUTH_DISABLED_FOR_TESTS',raising=False)

@pytest.mark.parametrize('token',['','short'])
def test_feed_is_off_without_a_long_token(monkeypatch,token):
    monkeypatch.setenv('DEALS_API_TOKEN',token)
    assert get(token).status_code==404

def test_token_is_required_and_opens_nothing_else(enabled):
    assert get('wrong').status_code==401
    with TestClient(app,follow_redirects=False) as client:
        assert client.get('/api/deals').status_code==401
        assert client.get('/deals',headers={'Authorization':f'Bearer {TOKEN}'}).headers['location']=='/login'

def test_lists_fresh_qualified_deals_once_and_cheapest_first(enabled):
    dear=add(1,3500);cheap=add(2,2000)
    add(1,3500,Watch(name='Astro Bot',max_cents=3600))
    add(3,9000);add(4,1000,at=time.time()-22000)
    add(5,1500,Watch(name='Astro Bot',max_cents=4000,active=False))
    response=get()
    assert [d['id'] for d in response.json()['deals']]==[f'deal-{cheap}',f'deal-{dear}']
    assert response.json()['deals'][0]['price_cents']==2000
    assert 'private seller text' not in response.text and 'Lyon' not in response.text

def test_shares_only_the_chosen_account(enabled,monkeypatch):
    add(1,2000);monkeypatch.setenv('DEALS_API_USER','someone-else')
    assert get().json()=={'deals':[]}

def test_hidden_deals_stay_hidden(enabled):
    add(1,2000)
    with db.connect() as conn:conn.execute('UPDATE matches SET hidden=1')
    assert get().json()=={'deals':[]}
