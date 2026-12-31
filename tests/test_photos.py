import json
import time

import pytest
from fastapi.testclient import TestClient

from app import db, service, sources
from app.models import Listing, Watch, photo_url
from app.web import app

VINTED='https://images1.vinted.net/t/05_x/310x430/1.webp?s=abc'
LBC='https://img.leboncoin.fr/api/v1/lbcpb1/images/8d/90/1.jpg?rule=ad-image'
EASY='https://xartdyafmb.cloudimg.io/https://cdn.easycash.fr/img/1.jpg?w=137&h=130&ci_sign=a'

def vinted(**photo):
    return sources.parse_vinted(json.dumps({'items':[{'id':1,'title':'Dyson V8','url':'/items/1','price':{'amount':'90','currency_code':'EUR'},**photo}]}))[0].image

def test_each_site_gives_its_photo():
    big={'url':'https://images1.vinted.net/t/05_x/f800/1.webp'}
    assert vinted(photo={**big,'thumbnails':[{'type':'thumb70x100','url':'x'},{'type':'thumb310x430','url':VINTED}]})==VINTED
    assert vinted(photo=big)==big['url']
    assert sources.parse_leboncoin([{'url':'https://www.leboncoin.fr/ad/velos/1','text':'Vélo\nPrix: 90 €','image':LBC}])[0].image==LBC
    card=f'<li class="block-link"><img src="{EASY.replace("&","&amp;")}"><a class="link-buy" href="https://bons-plans.easycash.fr/jeux-video/x-1">Jeu PS5</a><p class="infos-price-number">20 €</p></li>'
    assert sources.parse_easycash(card.encode())[0].image==EASY

@pytest.mark.parametrize('photo',[{},{'photo':None},{'photo':'x'},{'photo':{}},{'photo':{'thumbnails':[None],'url':'https://evil.test/a.jpg'}}])
def test_a_missing_or_strange_photo_never_loses_the_listing(photo):
    assert vinted(**photo)==''

@pytest.mark.parametrize('url',['http://images1.vinted.net/a','https://images1.vinted.net.evil.test/a','https://u:p@images1.vinted.net/a','javascript:alert(1)','https://[bad','https://images1.vinted.net:99999/a',LBC,'https://images1.vinted.net/'+'a'*1000])
def test_photos_only_come_from_the_site_itself(url):
    assert photo_url('vinted',url)==''

def test_card_shows_the_photo_and_keeps_it_when_a_later_check_has_none():
    listing=Listing(source='leboncoin',external_id='1',url='https://www.leboncoin.fr/ad/velos/1',title='Vélo',item_cents=9000,provenance='x',image=LBC)
    now=time.time()
    with db.connect() as conn:
        conn.execute('INSERT INTO watches(owner_id,data,next_at,created_at) VALUES(1,?,0,0)',(Watch(kind='product',name='Vélo',max_cents=20000).model_dump_json(),))
        db.put_listing(conn,listing,now);db.put_listing(conn,listing.model_copy(update={'image':''}),now)
        service.reevaluate_watch(conn,1,now)
    with TestClient(app) as client:
        page=client.get('/')
        assert f'<img src="{LBC}"' in page.text
        assert 'https://img.leboncoin.fr' in page.headers['content-security-policy'].split('img-src')[1].split(';')[0]
