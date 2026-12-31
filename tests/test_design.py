"""The pages must stay usable under the Content-Security-Policy, and light on a slow server."""
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db, feed, service
from app.models import Listing, Watch
from app.web import app

PAGES = ['/', '/deals', '/watches', '/watches/new', '/sources', '/activity', '/settings', '/import', '/admin/users', '/monitoring', '/account/password', '/login', '/forgot-password', '/reset-password']

def fill(count=1, **kw):
    now = time.time()
    with db.connect() as conn:
        conn.execute('INSERT INTO watches(owner_id,data,next_at,created_at) VALUES(1,?,0,0)', (Watch(kind='product', name='Dyson V8', max_cents=20000).model_dump_json(),))
        for n in range(count):
            db.put_listing(conn, Listing(**{**dict(source='vinted', external_id=str(n), url=f'https://www.vinted.fr/items/{n}', title=f'Dyson V8 number {n}', item_cents=10000 + n, provenance='x'), **kw}), now - n)
        service.reevaluate_watch(conn, 1, now)

@pytest.mark.parametrize('signed_in', [True, False])
def test_no_inline_style_or_script_that_the_browser_would_block(monkeypatch, signed_in):
    fill()
    if not signed_in: monkeypatch.delenv('APP_AUTH_DISABLED_FOR_TESTS')
    with TestClient(app) as client:
        for path in PAGES:
            text = client.get(path).text
            assert not re.search(r'\sstyle=|\son[a-z]+="|<style|<script(?![^>]*\ssrc=)', text), path
            for icon in re.findall(r'href="#(i-[a-z]+)"', text): assert f'id="{icon}"' in text, (path, icon)
            for asset in re.findall(r'(?:src|srcset|href)="(/static/[^"?]+)', text): assert client.get(asset).status_code == 200, asset

def test_visitors_see_the_welcome_page_and_nothing_private(monkeypatch):
    fill()
    monkeypatch.delenv('APP_AUTH_DISABLED_FOR_TESTS')
    with TestClient(app, follow_redirects=False) as client:
        page = client.get('/').text
        assert 'Name your price.' in page and 'number 0' not in page
        for path in ('/deals', '/watches', '/status'): assert client.get(path).headers['location'] == '/login'

def test_deals_are_paged_searched_and_sorted():
    fill(35)
    with TestClient(app) as client:
        first, second = client.get('/').text, client.get('/?page=2').text
        assert first.count('<article class="deal') == 30 and second.count('<article class="deal') == 5
        assert 'Page 1 of 2' in first and '35 new' in first
        assert client.get('/?q=NUMBER 34').text.count('<article class="deal') == 1
        assert 'number 0<' in client.get('/?sort=price').text.split('<article')[1]
        assert client.get('/?page=nonsense&state=nonsense&sort=nonsense').status_code == 200

def test_price_drop_and_position_against_the_budget():
    fill()
    with db.connect() as conn:
        conn.execute('UPDATE observations SET at=at-90000,item_cents=16000')
        row = db.put_listing(conn, Listing(source='vinted', external_id='0', url='https://www.vinted.fr/items/0', title='Dyson V8', item_cents=12000, provenance='x'), time.time())
        item, = feed.deals(conn, 1, {}, time.time())['items']
    assert (item['before'], item['change'], item['at'], item['low']) == (16000, -25, 60, 12000)

def test_status_counts_only_new_deals():
    fill()
    with TestClient(app) as client:
        assert client.get('/status?since=0').json()['new'] == 1
        assert client.get(f'/status?since={time.time()}').json() == {'checking': False, 'online': False, 'new': 0}
